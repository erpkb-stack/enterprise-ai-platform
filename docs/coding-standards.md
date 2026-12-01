# Coding standards
- Type hints everywhere; Pydantic at the edge, dataclasses inside. `ruff` clean.
- Routers translate HTTP only. Services take a `Principal` and an `AsyncSession`; they never read globals of the request.
- All time is UTC, all money is USD floats rounded at display, all latencies are milliseconds.
- Raise `AppError` subclasses; never leak internals. No silent `except`.
- Any new tenant table: `OrgMixin`, RLS migration, isolation test.
- Tests that need a real model are marked `live`; unit tests use the deterministic test engine.
