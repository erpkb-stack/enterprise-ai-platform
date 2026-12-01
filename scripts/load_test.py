"""Load test against a running stack. Measures the platform, not a language model: agents use the rule-based test engine.

  RATE_LIMIT_PER_MINUTE=1000000 docker compose up -d api worker
  backend/.venv/bin/python scripts/load_test.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import uuid

import httpx

BASE = os.environ.get("BASE_URL", "http://localhost:8410") + "/api/v1"


def pct(v: list[float], q: float) -> float:
    s = sorted(v)
    return s[min(len(s) - 1, int(q * len(s)))]


def report(name: str, lat: list[float], errors: int, wall: float) -> dict:
    r = {"test": name, "requests": len(lat) + errors, "errors": errors, "per_second": round(len(lat) / wall, 1),
         "p50_ms": round(pct(lat, .5)), "p95_ms": round(pct(lat, .95)), "p99_ms": round(pct(lat, .99))}
    print(json.dumps(r), flush=True)
    return r


async def storm(name: str, n: int, concurrency: int, fn) -> dict:
    sem, lat, errors = asyncio.Semaphore(concurrency), [], 0

    async def one(i: int) -> None:
        nonlocal errors
        async with sem:
            t = time.perf_counter()
            try:
                await fn(i)
                lat.append((time.perf_counter() - t) * 1000)
            except Exception as exc:
                errors += 1
                if errors < 3:
                    print("  error:", repr(exc)[:200], file=sys.stderr)

    start = time.perf_counter()
    await asyncio.gather(*(one(i) for i in range(n)))
    return report(name, lat, errors, time.perf_counter() - start)


async def main() -> None:
    tag = uuid.uuid4().hex[:8]
    async with httpx.AsyncClient(timeout=180, limits=httpx.Limits(max_connections=200)) as c:
        r = await c.post(f"{BASE}/auth/register", json={"organization": f"Load {tag}", "name": "L", "email": f"load-{tag}@example.com", "password": "Load-Passw0rd-long"})
        r.raise_for_status()
        c.headers["Authorization"] = "Bearer " + r.json()["data"]["access_token"]

        async def call(method: str, path: str, **kw):
            r = await c.request(method, BASE + path, **kw)
            if r.status_code >= 300:
                raise RuntimeError(f"{r.status_code} {r.text[:150]}")
            return r.json()["data"]

        # Lift this tenant's own provider limit, so the platform is measured rather than its throttle.
        test = next(p for p in await call("GET", "/providers") if p["kind"] == "test_engine")
        await call("PATCH", f"/providers/{test['id']}", json={"rate_limit_rpm": 100000})
        agent = await call("POST", "/agents", json={"name": "Load agent", "config": {
            "instructions": "Answer.", "model_settings": {"model": "test-engine"}, "tools": ["calculate"], "context_config": {"retrieval": "never"},
            "memory_config": {"enabled": False}, "execution_config": {"max_concurrent": 500}}})
        kb = await call("POST", "/knowledge-bases", json={"name": "Load base", "pipeline": {"embedding_model": "test-embed"}})
        for k in range(4):
            text = "\n".join(f"# Section {k}-{i}\nThe {w} subsystem {i} of module {k} has a limit of {i * 7 + k} units and is owned by team {w}."
                             for i, w in enumerate(["alpha", "bravo", "cobalt", "delta", "ember", "falcon", "garnet", "harbor"] * 30))
            await call("POST", f"/knowledge-bases/{kb['id']}/documents", files={"file": (f"load{k}.md", text.encode())})
        while any(d["status"] in ("queued", "processing") for d in await call("GET", f"/knowledge-bases/{kb['id']}/documents")):
            await asyncio.sleep(1)
        out = [await storm("API read (list agents)", 600, 40, lambda i: call("GET", "/agents"))]
        out.append(await storm("Hybrid retrieval over 960 passages", 300, 20, lambda i: call("POST", "/retrieval/search", json={
            "query": f"limit of the falcon subsystem {i % 240}", "knowledge_bases": [kb["id"]]})))
        out.append(await storm("Model gateway (test engine)", 400, 30, lambda i: call("POST", "/models/chat", json={
            "messages": [{"role": "user", "content": f"hello {i}"}], "model": "test-engine"})))

        async def run(i: int) -> None:
            d = await call("POST", f"/agents/{agent['slug']}/execute", json={"input": f'calculate "{i}*3"', "wait": True})
            if d["status"] != "completed":
                raise RuntimeError(f"{d['status']} {d['error']}")

        out.append(await storm("Concurrent agent runs with a tool, end to end", 100, 25, run))
        start = time.perf_counter()
        ids = [(await call("POST", f"/agents/{agent['slug']}/execute", json={"input": f'calculate "{i}+1"'}))["id"] for i in range(100)]
        while True:
            rows = await call("GET", "/executions?page_size=200")
            mine = [r["status"] for r in rows if r["id"] in set(ids)]
            if all(s in ("completed", "failed") for s in mine) and len(mine) == 100:
                break
            await asyncio.sleep(0.3)
        wall = time.perf_counter() - start
        print(json.dumps({"test": "Queue drain, 100 queued runs", "seconds": round(wall, 1), "per_second": round(100 / wall, 1),
                          "failed": mine.count("failed")}))
        if any(r["errors"] for r in out):
            sys.exit(1)


asyncio.run(main())
