"""Extension interfaces. Implement one, expose `register(registry)` in a module, and name that module in EIAOP_PLUGINS.

    def register(registry):
        registry.register_provider("my_vendor", MyProvider)
        registry.register_reranker("my_reranker", MyReranker())
        registry.register_tool_adapter("soap", my_adapter)
        registry.register_metric("politeness", my_metric)
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ModelProvider(Protocol):
    """Constructed as Provider(base_url, api_key). `stream` yields objects with text, tool_call, input_tokens, output_tokens."""

    kind: str

    def stream(self, req: Any) -> AsyncIterator[Any]: ...
    async def embed(self, model: str, texts: list[str]) -> list[list[float]]: ...
    async def list_models(self) -> list[str]: ...


@runtime_checkable
class Reranker(Protocol):
    async def score(self, query: str, docs: list[str]) -> list[float]: ...


@runtime_checkable
class ToolAdapter(Protocol):
    """Turns a registered tool's configuration and arguments into a JSON-serializable result."""

    async def __call__(self, ctx: Any, tool: Any, args: dict[str, Any]) -> Any: ...


@runtime_checkable
class Metric(Protocol):
    def __call__(self, answer: str, expected: dict[str, Any], sources: list[dict[str, Any]]) -> float: ...


@runtime_checkable
class MemoryBackend(Protocol):
    async def create(self, type: str, content: str, **kw: Any) -> dict[str, Any]: ...
    async def search(self, query: str, **kw: Any) -> list[dict[str, Any]]: ...
