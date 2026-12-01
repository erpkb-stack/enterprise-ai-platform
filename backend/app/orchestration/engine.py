"""Workflow engine port. The rest of the platform depends on this, never on a framework."""

from typing import Any, Protocol


class WorkflowEngine(Protocol):
    async def run(self, org_id: str, user_id: str, execution_id: str) -> None:
        """Start, or continue from the last checkpoint, until a terminal or waiting state."""

    async def resume(self, org_id: str, user_id: str, execution_id: str, decisions: dict[str, Any]) -> None:
        """Continue after human decisions."""


_engine: WorkflowEngine | None = None


def get_engine() -> WorkflowEngine:
    global _engine
    if _engine is None:
        from app.orchestration.langgraph_engine import LangGraphEngine

        _engine = LangGraphEngine()
    return _engine


def set_engine(engine: WorkflowEngine) -> None:
    global _engine
    _engine = engine
