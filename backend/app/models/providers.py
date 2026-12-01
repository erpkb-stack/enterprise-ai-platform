"""Vendor adapters. Each maps the neutral request to one wire format and back."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

from app.core.errors import ProviderError, ProviderUnconfigured
from app.models.base import ChatMessage, ChatRequest, Delta, HttpProvider, ToolCall


def _loads(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
        return value if isinstance(value, dict) else {"value": value}
    except json.JSONDecodeError:
        return {"_unparsed": str(raw)[:500]}


def _cid() -> str:
    return "call_" + uuid.uuid4().hex[:10]


class OllamaProvider(HttpProvider):
    kind = "ollama"
    requires_key = False

    async def stream(self, req: ChatRequest) -> AsyncIterator[Delta]:
        msgs = []
        for m in req.messages:
            d: dict[str, Any] = {"role": m.role, "content": m.content}
            if m.tool_calls:
                d["tool_calls"] = [{"function": {"name": t.name, "arguments": t.arguments}} for t in m.tool_calls]
            if m.role == "tool":
                d["tool_name"] = m.name
            msgs.append(d)
        payload: dict[str, Any] = {
            "model": req.model, "messages": msgs, "stream": True, "keep_alive": "20m",
            "options": {"num_predict": req.max_tokens, "num_ctx": int(req.options.get("num_ctx", 4096)),
                        **({"temperature": req.temperature} if req.temperature is not None else {})}}
        if req.tools:
            payload["tools"] = [{"type": "function", "function": {
                "name": t.name, "description": t.description, "parameters": t.input_schema}} for t in req.tools]
        if req.response_schema:
            payload["format"] = req.response_schema
        async for line in self._lines("/api/chat", payload, req.timeout_s):
            ev = json.loads(line)
            if ev.get("error"):
                raise ProviderError(f"Ollama: {ev['error']}", retryable=False)
            msg = ev.get("message") or {}
            for tc in msg.get("tool_calls") or []:
                fn = tc.get("function", {})
                yield Delta(tool_call=ToolCall(tc.get("id") or _cid(), fn.get("name", ""), _loads(fn.get("arguments"))))
            if msg.get("content"):
                yield Delta(text=msg["content"])
            if ev.get("done"):
                yield Delta(input_tokens=ev.get("prompt_eval_count", 0), output_tokens=ev.get("eval_count", 0),
                            finish_reason=ev.get("done_reason") or "stop")

    async def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        data = await self._json("POST", "/api/embed", {"model": model, "input": texts, "keep_alive": "20m"})
        return data["embeddings"]

    async def list_models(self) -> list[str]:
        return [m["name"] for m in (await self._json("GET", "/api/tags")).get("models", [])]


class OpenAICompatibleProvider(HttpProvider):
    kind = "openai_compatible"

    def __init__(self, base_url: str, api_key: str | None = None):
        super().__init__(base_url, api_key)
        # Self-hosted OpenAI-compatible servers commonly run without a key.
        self.requires_key = "api.openai.com" in base_url or "huggingface.co" in base_url

    async def stream(self, req: ChatRequest) -> AsyncIterator[Delta]:
        msgs = []
        for m in req.messages:
            d: dict[str, Any] = {"role": m.role, "content": m.content}
            if m.tool_calls:
                d["tool_calls"] = [{"id": t.id, "type": "function", "function": {
                    "name": t.name, "arguments": json.dumps(t.arguments)}} for t in m.tool_calls]
            if m.role == "tool":
                d["tool_call_id"] = m.tool_call_id
            msgs.append(d)
        payload: dict[str, Any] = {"model": req.model, "messages": msgs, "stream": True,
                                   "stream_options": {"include_usage": True},
                                   req.options.get("max_tokens_param", "max_tokens"): req.max_tokens}
        if req.temperature is not None:
            payload["temperature"] = req.temperature
        if req.tools:
            payload["tools"] = [{"type": "function", "function": {
                "name": t.name, "description": t.description, "parameters": t.input_schema}} for t in req.tools]
        if req.response_schema:
            payload["response_format"] = {"type": "json_schema", "json_schema": {
                "name": "response", "schema": req.response_schema}}
        calls: dict[int, dict[str, str]] = {}
        async for ev in self._sse("/chat/completions", payload, req.timeout_s):
            if usage := ev.get("usage"):
                yield Delta(input_tokens=usage.get("prompt_tokens", 0), output_tokens=usage.get("completion_tokens", 0))
            for choice in ev.get("choices") or []:
                delta = choice.get("delta") or {}
                if delta.get("content"):
                    yield Delta(text=delta["content"])
                for tc in delta.get("tool_calls") or []:
                    slot = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "args": ""})
                    slot["id"] = tc.get("id") or slot["id"]
                    fn = tc.get("function") or {}
                    slot["name"] += fn.get("name") or ""
                    slot["args"] += fn.get("arguments") or ""
                if choice.get("finish_reason"):
                    yield Delta(finish_reason=choice["finish_reason"])
        for slot in calls.values():
            yield Delta(tool_call=ToolCall(slot["id"] or _cid(), slot["name"], _loads(slot["args"])))

    async def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        data = await self._json("POST", "/embeddings", {"model": model, "input": texts})
        return [d["embedding"] for d in data["data"]]

    async def list_models(self) -> list[str]:
        return [m["id"] for m in (await self._json("GET", "/models")).get("data", [])]


class HuggingFaceProvider(OpenAICompatibleProvider):
    """Hugging Face Inference Providers (OpenAI-compatible router)."""

    kind = "huggingface"


class AnthropicProvider(HttpProvider):
    kind = "anthropic"

    def _headers(self) -> dict[str, str]:
        return {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"}

    async def stream(self, req: ChatRequest) -> AsyncIterator[Delta]:
        system = "\n\n".join(m.content for m in req.messages if m.role == "system")
        msgs: list[dict[str, Any]] = []
        for m in req.messages:
            if m.role == "system":
                continue
            if m.role == "tool":
                block = {"type": "tool_result", "tool_use_id": m.tool_call_id, "content": m.content}
                if msgs and msgs[-1]["role"] == "user" and isinstance(msgs[-1]["content"], list):
                    msgs[-1]["content"].append(block)
                else:
                    msgs.append({"role": "user", "content": [block]})
            elif m.tool_calls:
                content: list[dict[str, Any]] = [{"type": "text", "text": m.content}] if m.content else []
                content += [{"type": "tool_use", "id": t.id, "name": t.name, "input": t.arguments} for t in m.tool_calls]
                msgs.append({"role": "assistant", "content": content})
            else:
                msgs.append({"role": m.role, "content": m.content})
        payload: dict[str, Any] = {"model": req.model, "messages": msgs, "max_tokens": req.max_tokens, "stream": True}
        if system:
            payload["system"] = system
        # Current Claude models reject sampling parameters; opt in per model through options.
        if req.temperature is not None and req.options.get("supports_temperature"):
            payload["temperature"] = req.temperature
        if req.tools:
            payload["tools"] = [{"name": t.name, "description": t.description, "input_schema": t.input_schema}
                                for t in req.tools]
        if req.response_schema:
            payload["output_config"] = {"format": {"type": "json_schema", "schema": req.response_schema}}
        block: dict[str, Any] = {}
        async for ev in self._sse("/v1/messages", payload, req.timeout_s):
            kind = ev.get("type")
            if kind == "message_start":
                usage = ev["message"].get("usage", {})
                yield Delta(input_tokens=usage.get("input_tokens", 0) + usage.get("cache_read_input_tokens", 0)
                            + usage.get("cache_creation_input_tokens", 0))
            elif kind == "content_block_start":
                block = {**ev["content_block"], "json": ""}
            elif kind == "content_block_delta":
                d = ev["delta"]
                if d["type"] == "text_delta":
                    yield Delta(text=d["text"])
                elif d["type"] == "input_json_delta":
                    block["json"] += d["partial_json"]
            elif kind == "content_block_stop" and block.get("type") == "tool_use":
                yield Delta(tool_call=ToolCall(block["id"], block["name"], _loads(block["json"])))
                block = {}
            elif kind == "message_delta":
                yield Delta(output_tokens=ev.get("usage", {}).get("output_tokens"),
                            finish_reason=ev["delta"].get("stop_reason"))
            elif kind == "error":
                err = ev.get("error", {})
                raise ProviderError(f"Anthropic: {err.get('type')}", {"body": err.get("message", "")[:300]},
                                    err.get("type") in ("overloaded_error", "api_error", "rate_limit_error"))

    async def list_models(self) -> list[str]:
        return [m["id"] for m in (await self._json("GET", "/v1/models")).get("data", [])]


class GeminiProvider(HttpProvider):
    kind = "gemini"

    def _headers(self) -> dict[str, str]:
        return {"x-goog-api-key": self.api_key}

    @classmethod
    def _schema(cls, s: Any) -> Any:
        """Gemini accepts an OpenAPI subset: drop unsupported keywords."""
        if isinstance(s, dict):
            return {k: cls._schema(v) for k, v in s.items()
                    if k not in ("additionalProperties", "$schema", "title", "default", "examples")}
        return [cls._schema(x) for x in s] if isinstance(s, list) else s

    async def stream(self, req: ChatRequest) -> AsyncIterator[Delta]:
        contents: list[dict[str, Any]] = []
        for m in req.messages:
            if m.role == "system":
                continue
            if m.role == "tool":
                parts = [{"functionResponse": {"name": m.name, "response": {"result": m.content}}}]
                role = "user"
            elif m.tool_calls:
                parts = [{"functionCall": {"name": t.name, "args": t.arguments}} for t in m.tool_calls]
                role = "model"
            else:
                parts, role = [{"text": m.content}], "model" if m.role == "assistant" else "user"
            contents.append({"role": role, "parts": parts})
        config: dict[str, Any] = {"maxOutputTokens": req.max_tokens}
        if req.temperature is not None:
            config["temperature"] = req.temperature
        if req.response_schema:
            config |= {"responseMimeType": "application/json", "responseSchema": self._schema(req.response_schema)}
        payload: dict[str, Any] = {"contents": contents, "generationConfig": config}
        if system := "\n\n".join(m.content for m in req.messages if m.role == "system"):
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        if req.tools:
            payload["tools"] = [{"functionDeclarations": [
                {"name": t.name, "description": t.description, "parameters": self._schema(t.input_schema)}
                for t in req.tools]}]
        async for ev in self._sse(f"/v1beta/models/{req.model}:streamGenerateContent?alt=sse", payload, req.timeout_s):
            for cand in ev.get("candidates") or []:
                for part in (cand.get("content") or {}).get("parts") or []:
                    if "text" in part and not part.get("thought"):
                        yield Delta(text=part["text"])
                    if "functionCall" in part:
                        fc = part["functionCall"]
                        yield Delta(tool_call=ToolCall(fc.get("id") or _cid(), fc["name"], fc.get("args") or {}))
                if cand.get("finishReason"):
                    yield Delta(finish_reason=cand["finishReason"])
            if usage := ev.get("usageMetadata"):
                yield Delta(input_tokens=usage.get("promptTokenCount", 0), output_tokens=usage.get("candidatesTokenCount", 0))

    async def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        data = await self._json("POST", f"/v1beta/models/{model}:batchEmbedContents", {"requests": [
            {"model": f"models/{model}", "content": {"parts": [{"text": t}]}, "outputDimensionality": 768} for t in texts]})
        return [e["values"] for e in data["embeddings"]]

    async def list_models(self) -> list[str]:
        return [m["name"].removeprefix("models/") for m in (await self._json("GET", "/v1beta/models")).get("models", [])]


class TransformersProvider:
    """In-process Hugging Face Transformers. Needs requirements-ml.txt; reports unconfigured otherwise."""

    kind = "transformers"

    def __init__(self, base_url: str = "", api_key: str | None = None):
        self._pipes: dict[str, Any] = {}
        self._encoders: dict[str, Any] = {}

    async def aclose(self) -> None:
        self._pipes.clear()

    def _pipe(self, model: str) -> Any:
        try:
            from transformers import pipeline
        except ImportError as exc:
            raise ProviderUnconfigured("Transformers is not installed: pip install -r requirements-ml.txt") from exc
        if model not in self._pipes:
            self._pipes[model] = pipeline("text-generation", model=model)
        return self._pipes[model]

    async def stream(self, req: ChatRequest) -> AsyncIterator[Delta]:
        pipe = await asyncio.to_thread(self._pipe, req.model)
        msgs = [{"role": m.role if m.role != "tool" else "user", "content": m.content} for m in req.messages]
        out = await asyncio.to_thread(pipe, msgs, max_new_tokens=req.max_tokens, return_full_text=False)
        text = out[0]["generated_text"]
        yield Delta(text=text)
        yield Delta(input_tokens=sum(len(pipe.tokenizer.encode(m.content)) for m in req.messages),
                    output_tokens=len(pipe.tokenizer.encode(text)), finish_reason="stop")

    async def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise ProviderUnconfigured("sentence-transformers is not installed") from exc
        if model not in self._encoders:
            self._encoders[model] = await asyncio.to_thread(SentenceTransformer, model)
        return (await asyncio.to_thread(self._encoders[model].encode, texts)).tolist()

    async def list_models(self) -> list[str]:
        self._pipe  # noqa: B018 - availability is proven on first use
        return list(self._pipes)


__all__ = ["ChatMessage", "OllamaProvider", "OpenAICompatibleProvider", "AnthropicProvider", "GeminiProvider",
           "HuggingFaceProvider", "TransformersProvider"]
