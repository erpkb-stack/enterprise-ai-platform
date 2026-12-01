from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from app.core.errors import OperationTimeout, ProviderError, ProviderUnconfigured


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "arguments": self.arguments}


@dataclass
class ChatMessage:
    role: str  # system | user | assistant | tool
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"role": self.role, "content": self.content, "tool_calls": [t.to_dict() for t in self.tool_calls],
                "tool_call_id": self.tool_call_id, "name": self.name}

    @staticmethod
    def from_dict(d: dict[str, Any]) -> ChatMessage:
        return ChatMessage(d["role"], d.get("content") or "", [ToolCall(**t) for t in d.get("tool_calls") or []],
                           d.get("tool_call_id"), d.get("name"))


@dataclass
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass
class ChatRequest:
    messages: list[ChatMessage]
    model: str = ""
    tools: list[ToolSpec] = field(default_factory=list)
    response_schema: dict[str, Any] | None = None
    temperature: float | None = 0.1
    max_tokens: int = 512
    timeout_s: float = 300
    options: dict[str, Any] = field(default_factory=dict)


@dataclass
class Delta:
    text: str = ""
    tool_call: ToolCall | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    finish_reason: str | None = None


class ModelProvider(Protocol):
    """Everything the platform needs from a vendor. Application code never sees vendor types."""

    kind: str

    def stream(self, req: ChatRequest) -> AsyncIterator[Delta]: ...
    async def embed(self, model: str, texts: list[str]) -> list[list[float]]: ...
    async def list_models(self) -> list[str]: ...


class HttpProvider:
    kind = "http"
    requires_key = True

    def __init__(self, base_url: str, api_key: str | None = None):
        self.base_url, self.api_key = base_url.rstrip("/"), api_key or ""
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(300, connect=8))

    async def aclose(self) -> None:
        await self._client.aclose()

    def _ready(self) -> None:
        if self.requires_key and not self.api_key:
            raise ProviderUnconfigured(f"{self.kind} is not configured: no API key", {"provider": self.kind})

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    @staticmethod
    def _raise(status: int, body: str) -> None:
        if status >= 400:
            retryable = status in (408, 409, 429) or status >= 500
            raise ProviderError(f"Provider returned HTTP {status}", {"status": status, "body": body[:300]}, retryable)

    async def _lines(self, path: str, payload: dict[str, Any], timeout: float) -> AsyncIterator[str]:
        self._ready()
        try:
            async with self._client.stream("POST", self.base_url + path, json=payload, headers=self._headers(),
                                           timeout=httpx.Timeout(timeout, connect=8)) as resp:
                if resp.status_code >= 400:
                    self._raise(resp.status_code, (await resp.aread()).decode(errors="replace"))
                async for line in resp.aiter_lines():
                    if line:
                        yield line
        except httpx.TimeoutException as exc:
            raise OperationTimeout(f"{self.kind} timed out") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"Cannot reach {self.kind}: {type(exc).__name__}") from exc

    async def _sse(self, path: str, payload: dict[str, Any], timeout: float) -> AsyncIterator[dict[str, Any]]:
        async for line in self._lines(path, payload, timeout):
            if line.startswith("data:"):
                data = line[5:].strip()
                if data and data != "[DONE]":
                    yield json.loads(data)

    async def _json(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        self._ready()
        try:
            resp = await self._client.request(method, self.base_url + path, json=payload, headers=self._headers(),
                                              timeout=120)
        except httpx.HTTPError as exc:
            raise ProviderError(f"Cannot reach {self.kind}: {type(exc).__name__}") from exc
        self._raise(resp.status_code, resp.text)
        return resp.json()

    async def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        raise ProviderUnconfigured(f"{self.kind} has no embeddings endpoint")

    async def list_models(self) -> list[str]:
        return []
