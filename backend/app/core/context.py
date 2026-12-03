"""Who and what the current work is for. Set at the edges (request, job, agent run), read by the model gateway."""

from contextvars import ContextVar

user_id_var: ContextVar[str | None] = ContextVar("user_id", default=None)
agent_id_var: ContextVar[str | None] = ContextVar("agent_id", default=None)
