"""Extension point: other teams register capabilities without editing platform code."""

import importlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from app.core.config import get_settings
from app.core.logging import get_logger

log = get_logger(__name__)


@dataclass
class PlatformRegistry:
    tools: dict[str, Any] = field(default_factory=dict)
    tool_adapters: dict[str, Callable[..., Awaitable[Any]]] = field(default_factory=dict)
    providers: dict[str, Callable[..., Any]] = field(default_factory=dict)
    rerankers: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, Callable[..., float]] = field(default_factory=dict)

    def register_tool(self, tool: Any) -> None:
        self.tools[tool.name] = tool

    def register_tool_adapter(self, kind: str, adapter: Callable[..., Awaitable[Any]]) -> None:
        self.tool_adapters[kind] = adapter

    def register_provider(self, kind: str, factory: Callable[..., Any]) -> None:
        self.providers[kind] = factory

    def register_reranker(self, name: str, reranker: Any) -> None:
        self.rerankers[name] = reranker

    def register_metric(self, name: str, fn: Callable[..., float]) -> None:
        self.metrics[name] = fn


registry = PlatformRegistry()


def load_plugins() -> None:
    for name in filter(None, (p.strip() for p in get_settings().eiaop_plugins.split(","))):
        module = importlib.import_module(name)
        module.register(registry)
        log.info("plugin loaded", extra={"ctx": {"plugin": name}})
