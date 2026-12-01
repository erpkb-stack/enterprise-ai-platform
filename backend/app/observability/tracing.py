"""One span API, two sinks: OpenTelemetry (exported when OTLP is configured) and the platform span store.

Spans are buffered per trace and written in one transaction when the root closes, so tracing never adds a
database round trip to the hot path, and a tracing failure never fails the request.
"""

import secrets
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from app.core.config import get_settings
from app.core.logging import get_logger, scrub, trace_id_var

log = get_logger(__name__)
_tracer = trace.get_tracer("eiaop")


@dataclass
class SpanData:
    trace_id: str
    span_id: str
    parent_id: str | None
    name: str
    kind: str
    started_at: datetime
    attributes: dict[str, Any] = field(default_factory=dict)
    status: str = "ok"
    duration_ms: float = 0.0

    def set(self, **attrs: Any) -> None:
        self.attributes.update(attrs)


@dataclass
class _TraceState:
    org_id: str
    trace_id: str
    spans: list[SpanData] = field(default_factory=list)
    depth: int = 0


_state: ContextVar[_TraceState | None] = ContextVar("trace_state", default=None)
_current: ContextVar[SpanData | None] = ContextVar("current_span", default=None)


def setup_otel(service: str) -> None:
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider

    provider = TracerProvider(resource=Resource.create({"service.name": service}))
    endpoint = get_settings().otel_exporter_otlp_endpoint
    if endpoint:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint.rstrip("/") + "/v1/traces")))
    trace.set_tracer_provider(provider)


def preview(value: Any, limit: int = 600) -> str:
    """Redacted, bounded rendering of a payload for traces."""
    from app.security.pii import redact

    text = redact(scrub(value if isinstance(value, str) else repr(value))).text
    return text if len(text) <= limit else text[:limit] + "…"


def current_trace_id() -> str | None:
    state = _state.get()
    return state.trace_id if state else None


@asynccontextmanager
async def span(name: str, kind: str, org_id: str | None = None, trace_id: str | None = None,
               **attrs: Any) -> AsyncIterator[SpanData]:
    state = _state.get()
    state_token = None
    if state is None:
        state = _TraceState(org_id=org_id or "", trace_id=trace_id or secrets.token_hex(16))
        state_token = _state.set(state)
        trace_id_var.set(state.trace_id)
    parent = _current.get() if state_token is None else None
    data = SpanData(state.trace_id, secrets.token_hex(8), parent.span_id if parent else None, name, kind,
                    datetime.now(UTC), {k: v for k, v in attrs.items() if v is not None})
    token = _current.set(data)
    start = time.perf_counter()
    with _tracer.start_as_current_span(name, attributes={"eiaop.kind": kind, "eiaop.trace_id": state.trace_id}) as otel:
        try:
            yield data
        except BaseException as exc:
            # Pausing for a human is expected control flow, not an error.
            waiting = type(exc).__name__ in ("ApprovalRequired", "GraphInterrupt", "GeneratorExit")
            data.status = "waiting" if waiting else "error"
            if not waiting:
                data.attributes["error"] = preview(f"{type(exc).__name__}: {exc}", 300)
                otel.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            raise
        finally:
            data.duration_ms = (time.perf_counter() - start) * 1000
            for key, value in data.attributes.items():
                if isinstance(value, str | int | float | bool):
                    otel.set_attribute(f"eiaop.{key}", value)
            state.spans.append(data)
            _current.reset(token)
            if state_token is not None:
                _state.reset(state_token)
                trace_id_var.set("")
                await _flush(state)


async def _flush(state: _TraceState) -> None:
    if not state.org_id:
        return
    from app.database.models import TraceSpan
    from app.database.session import tenant_session

    try:
        async with tenant_session(state.org_id) as db:
            db.add_all(
                TraceSpan(organization_id=state.org_id, trace_id=s.trace_id, span_id=s.span_id, parent_span_id=s.parent_id,
                          name=s.name, kind=s.kind, status=s.status, started_at=s.started_at, duration_ms=s.duration_ms,
                          attributes=s.attributes)
                for s in state.spans
            )
    except Exception:
        log.exception("span flush failed")
