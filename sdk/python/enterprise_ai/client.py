"""Typed access to the platform API.

    with Client("http://localhost:8410", api_key="eiaop_…") as ai:
        run = ai.agents.run("research-agent", "Summarize the Atlas decisions")
        print(run["output"], run["citations"])
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx

TERMINAL = {"completed", "failed", "cancelled", "waiting_approval"}


class PlatformError(Exception):
    def __init__(self, code: str, message: str, status: int, details: dict[str, Any], request_id: str | None):
        super().__init__(f"{code}: {message}")
        self.code, self.message, self.status, self.details, self.request_id = code, message, status, details, request_id


class Client:
    def __init__(self, base_url: str, api_key: str, timeout: float = 60, retries: int = 2):
        self._http = httpx.Client(base_url=base_url.rstrip("/") + "/api/v1", headers={"X-API-Key": api_key}, timeout=timeout)
        self._retries = retries
        self.agents, self.workflows = Agents(self), Workflows(self)
        self.tools, self.mcp = Tools(self), Mcp(self)
        self.knowledge, self.memory = Knowledge(self), Memory(self)
        self.analytics, self.models = Analytics(self), Models(self)
        self.evaluation, self.webhooks = Evaluation(self), Webhooks(self)

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    @staticmethod
    def _raise(r: httpx.Response) -> None:
        if r.status_code >= 400:
            try:
                body = r.json()
            except json.JSONDecodeError:
                body = {}
            e = body.get("error", {})
            raise PlatformError(e.get("code", "http_error"), e.get("message", r.reason_phrase), r.status_code, e.get("details", {}),
                                body.get("meta", {}).get("request_id"))

    def call(self, method: str, path: str, **kw: Any) -> Any:
        """Retries reads, and writes that carry an Idempotency-Key. Anything else is sent exactly once."""
        safe = method == "GET" or "Idempotency-Key" in kw.get("headers", {})
        for attempt in range(self._retries + 1):
            try:
                r = self._http.request(method, path, **kw)
            except httpx.TransportError:
                if not safe or attempt == self._retries:
                    raise
            else:
                if r.status_code not in (429, 502, 503, 504) or not safe or attempt == self._retries:
                    self._raise(r)
                    return r.json()["data"]
            time.sleep(0.5 * 2**attempt)
        raise AssertionError

    def wait(self, path: str, timeout: float = 1800, every: float = 1.0) -> dict[str, Any]:
        end = time.monotonic() + timeout
        while True:
            d = self.call("GET", path)
            if d["status"] in TERMINAL:
                return d
            if time.monotonic() > end:
                raise TimeoutError(f"{path} is still {d['status']}")
            time.sleep(every)


class _Api:
    def __init__(self, c: Client):
        self._c = c


class Agents(_Api):
    def list(self) -> list[dict[str, Any]]:
        return self._c.call("GET", "/agents", params={"page_size": 200})

    def get(self, ref: str) -> dict[str, Any]:
        return self._c.call("GET", f"/agents/{ref}")

    def create(self, name: str, instructions: str, *, description: str = "", model: str = "auto", tools: list[str] | None = None,
               **config: Any) -> dict[str, Any]:
        cfg = {"instructions": instructions, "model_settings": {"model": model}, "tools": tools or [], **config}
        return self._c.call("POST", "/agents", json={"name": name, "description": description, "config": cfg})

    def update(self, ref: str, config: dict[str, Any], changelog: str = "") -> dict[str, Any]:
        return self._c.call("PATCH", f"/agents/{ref}", json={"config": config, "changelog": changelog})

    def publish(self, ref: str, environment: str, version: int) -> dict[str, Any]:
        return self._c.call("POST", f"/agents/{ref}/publish", json={"environment": environment, "version": version})

    def route(self, text: str) -> dict[str, Any]:
        return self._c.call("POST", "/agents/route", json={"input": text})

    def run(self, ref: str, text: str, *, environment: str | None = None, idempotency_key: str | None = None,
            timeout: float = 1800) -> dict[str, Any]:
        key = idempotency_key or uuid.uuid4().hex
        ex = self._c.call("POST", f"/agents/{ref}/execute", json={"input": text, "environment": environment},
                          headers={"Idempotency-Key": key})
        return self._c.wait(f"/executions/{ex['id']}", timeout)

    def stream(self, ref: str, text: str) -> Iterator[dict[str, Any]]:
        with self._c._http.stream("POST", f"/agents/{ref}/execute/stream", json={"input": text}, timeout=None) as r:
            if r.status_code >= 400:
                r.read()
                Client._raise(r)
            for line in r.iter_lines():
                if line.startswith("data: "):
                    event = json.loads(line[6:])
                    if event["type"] != "ping":
                        yield event


class Workflows(_Api):
    def list(self) -> list[dict[str, Any]]:
        return self._c.call("GET", "/workflows")

    def create(self, name: str, nodes: list[dict[str, Any]], edges: list[dict[str, Any]], description: str = "") -> dict[str, Any]:
        return self._c.call("POST", "/workflows", json={"name": name, "description": description,
                                                        "definition": {"nodes": nodes, "edges": edges}})

    def run(self, workflow_id: str, question: str, *, idempotency_key: str | None = None, timeout: float = 3600) -> dict[str, Any]:
        ex = self._c.call("POST", f"/workflows/{workflow_id}/execute", json={"input": {"question": question}},
                          headers={"Idempotency-Key": idempotency_key or uuid.uuid4().hex})
        return self._c.wait(f"/workflow-executions/{ex['id']}", timeout)

    def decide(self, approval_id: str, approved: bool, comment: str = "") -> dict[str, Any]:
        return self._c.call("POST", f"/approvals/{approval_id}/decide", json={"approved": approved, "comment": comment})


class Tools(_Api):
    def list(self) -> list[dict[str, Any]]:
        return self._c.call("GET", "/tools")

    def register(self, name: str, description: str, kind: str, config: dict[str, Any], input_schema: dict[str, Any],
                 **kw: Any) -> dict[str, Any]:
        return self._c.call("POST", "/tools", json={"name": name, "description": description, "kind": kind, "config": config,
                                                    "input_schema": input_schema, **kw})

    def execute(self, tool_id: str, **arguments: Any) -> dict[str, Any]:
        return self._c.call("POST", f"/tools/{tool_id}/execute", json={"arguments": arguments})


class Mcp(_Api):
    def register(self, name: str, url: str, token: str | None = None, description: str = "") -> dict[str, Any]:
        return self._c.call("POST", "/mcp-servers", json={"name": name, "url": url, "description": description, "token": token,
                                                          "auth_type": "bearer" if token else "none"})

    def connect(self, server_id: str) -> dict[str, Any]:
        return self._c.call("POST", f"/mcp-servers/{server_id}/connect")


class Knowledge(_Api):
    def create_base(self, name: str, **pipeline: Any) -> dict[str, Any]:
        return self._c.call("POST", "/knowledge-bases", json={"name": name, "pipeline": pipeline})

    def upload(self, base_id: str, path: str | Path) -> dict[str, Any]:
        p = Path(path)
        return self._c.call("POST", f"/knowledge-bases/{base_id}/documents", files={"file": (p.name, p.read_bytes())})

    def search(self, query: str, **kw: Any) -> dict[str, Any]:
        return self._c.call("POST", "/retrieval/search", json={"query": query, **kw})

    def answer(self, query: str, **kw: Any) -> dict[str, Any]:
        return self._c.call("POST", "/retrieval/answer", json={"query": query, **kw}, timeout=900)


class Memory(_Api):
    def create(self, type: str, content: str, **kw: Any) -> dict[str, Any]:
        return self._c.call("POST", "/memory", json={"type": type, "content": content, **kw})

    def search(self, query: str, **kw: Any) -> list[dict[str, Any]]:
        return self._c.call("POST", "/memory/search", json={"query": query, **kw})


class Analytics(_Api):
    def ask(self, question: str, *, data_source: str | None = None, timeout: float = 1800) -> dict[str, Any]:
        q = self._c.call("POST", "/analytics/ask", json={"question": question, "data_source": data_source})
        return self._c.wait(f"/analytics/queries/{q['id']}", timeout)

    def sql(self, sql: str, data_source: str) -> dict[str, Any]:
        return self._c.call("POST", "/analytics/execute", json={"sql": sql, "data_source": data_source})


class Models(_Api):
    def list(self) -> list[dict[str, Any]]:
        return self._c.call("GET", "/models")

    def route(self, **task: Any) -> list[dict[str, Any]]:
        return self._c.call("POST", "/models/route", json=task)

    def chat(self, messages: list[dict[str, str]], model: str = "auto", max_tokens: int = 256) -> dict[str, Any]:
        return self._c.call("POST", "/models/chat", json={"messages": messages, "model": model, "max_tokens": max_tokens}, timeout=900)


class Evaluation(_Api):
    def create_dataset(self, name: str, kind: str, cases: list[dict[str, Any]]) -> dict[str, Any]:
        return self._c.call("POST", "/evaluation/datasets", json={"name": name, "kind": kind, "cases": cases})

    def run(self, dataset_id: str, name: str, target: dict[str, Any], timeout: float = 7200) -> dict[str, Any]:
        r = self._c.call("POST", "/evaluation/runs", json={"dataset_id": dataset_id, "name": name, "target": target})
        return self._c.wait(f"/evaluation/runs/{r['id']}", timeout)

    def compare_versions(self, dataset_id: str, agent: str, baseline: int, candidate: int, timeout: float = 7200) -> dict[str, Any]:
        r = self._c.call("POST", "/evaluation/compare-versions", json={
            "dataset_id": dataset_id, "agent": agent, "baseline_version": baseline, "candidate_version": candidate})
        return self._c.wait(f"/evaluation/runs/{r['candidate_run_id']}", timeout)["comparison"]


class Webhooks(_Api):
    def create(self, url: str, events: list[str]) -> dict[str, Any]:
        return self._c.call("POST", "/webhooks", json={"url": url, "events": events})
