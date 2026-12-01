"""Read-only database adapters. Each enforces read-only at the connection as well as in the SQL policy."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Protocol

from sqlalchemy import event, inspect, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from app.core.errors import OperationTimeout, ProviderError, ValidationFailed


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[list[Any]]
    latency_ms: float


class DatabaseAdapter(Protocol):
    dialect: str

    async def introspect(self) -> dict[str, Any]: ...
    async def estimate_cost(self, sql: str) -> float | None: ...
    async def execute(self, sql: str, row_limit: int, timeout_s: float, params: dict[str, Any] | None = None) -> QueryResult: ...
    async def close(self) -> None: ...


def _clean(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, datetime):
        return v.isoformat(sep=" ", timespec="seconds")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, int | float | str | bool | list | dict) or v is None:
        return v
    return str(v)


class SqlAlchemyAdapter:
    dialect = ""

    def __init__(self, dsn: str):
        self.engine: AsyncEngine = create_async_engine(dsn, pool_size=3, max_overflow=2, pool_pre_ping=True)

    async def close(self) -> None:
        await self.engine.dispose()

    async def introspect(self) -> dict[str, Any]:
        def read(conn: Any) -> dict[str, Any]:
            insp = inspect(conn)
            tables: dict[str, Any] = {}
            for name in sorted(insp.get_table_names()):
                tables[name] = {
                    "columns": {c["name"]: str(c["type"]).split("(")[0].lower() for c in insp.get_columns(name)},
                    "primary_key": insp.get_pk_constraint(name).get("constrained_columns", []),
                    "foreign_keys": [{"columns": f["constrained_columns"], "ref_table": f["referred_table"],
                                      "ref_columns": f["referred_columns"]} for f in insp.get_foreign_keys(name)]}
            return tables

        async with self.engine.connect() as conn:
            return {"tables": await conn.run_sync(read)}

    async def _begin(self, conn: AsyncConnection, timeout_s: float) -> None:
        raise NotImplementedError

    async def execute(self, sql: str, row_limit: int, timeout_s: float, params: dict[str, Any] | None = None) -> QueryResult:
        start = time.perf_counter()
        try:
            async with asyncio.timeout(timeout_s + 2), self.engine.connect() as conn:
                await self._begin(conn, timeout_s)
                # exec_driver_sql avoids ':' in literals being read as bind markers when there are none.
                res = await (conn.execute(text(sql), params) if params else conn.exec_driver_sql(sql))
                rows = [[_clean(v) for v in r] for r in res.fetchmany(row_limit)]
                cols = list(res.keys())
                await conn.rollback()
        except TimeoutError as exc:
            raise OperationTimeout("The query exceeded its time limit") from exc
        except Exception as exc:
            msg = str(getattr(exc, "orig", exc)).split("\n")[0][:240]
            if any(w in msg.lower() for w in ("timeout", "interrupted", "canceling statement", "maximum statement")):
                raise OperationTimeout("The query exceeded its time limit") from exc
            raise ProviderError(f"Database error: {msg}", retryable=False) from exc
        return QueryResult(cols, rows, (time.perf_counter() - start) * 1000)


class PostgresAdapter(SqlAlchemyAdapter):
    dialect = "postgres"

    async def _begin(self, conn: AsyncConnection, timeout_s: float) -> None:
        await conn.execute(text("SET TRANSACTION READ ONLY"))
        await conn.execute(text(f"SET LOCAL statement_timeout = {int(timeout_s * 1000)}"))

    async def estimate_cost(self, sql: str) -> float | None:
        res = await self.execute(f"EXPLAIN (FORMAT JSON) {sql}", 1, 10)
        plan = res.rows[0][0]
        if isinstance(plan, str):
            plan = json.loads(plan)
        return float(plan[0]["Plan"]["Total Cost"])


class MySQLAdapter(SqlAlchemyAdapter):
    dialect = "mysql"

    async def _begin(self, conn: AsyncConnection, timeout_s: float) -> None:
        await conn.exec_driver_sql("SET SESSION TRANSACTION READ ONLY")
        await conn.exec_driver_sql(f"SET SESSION max_execution_time = {int(timeout_s * 1000)}")

    async def estimate_cost(self, sql: str) -> float | None:
        res = await self.execute(f"EXPLAIN FORMAT=JSON {sql}", 1, 10)
        return float(json.loads(res.rows[0][0])["query_block"]["cost_info"]["query_cost"])


class SQLiteAdapter(SqlAlchemyAdapter):
    dialect = "sqlite"

    def __init__(self, dsn: str):
        path = dsn.split("///", 1)[-1].split("?")[0]
        super().__init__(f"sqlite+aiosqlite:///file:{path}?mode=ro&uri=true")

        @event.listens_for(self.engine.sync_engine, "connect")
        def _readonly(dbapi_conn: Any, _: Any) -> None:
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA query_only = ON")
            cur.close()

    async def _begin(self, conn: AsyncConnection, timeout_s: float) -> None:
        deadline = time.monotonic() + timeout_s
        raw = await conn.get_raw_connection()
        await raw.driver_connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 10_000)

    async def estimate_cost(self, sql: str) -> float | None:
        return None  # SQLite exposes no planner cost; the time and row limits still apply.


ADAPTERS: dict[str, type[SqlAlchemyAdapter]] = {
    "postgresql": PostgresAdapter, "mysql": MySQLAdapter, "sqlite": SQLiteAdapter}
_PREFIX = {"postgresql": "postgresql+asyncpg://", "mysql": "mysql+aiomysql://", "sqlite": "sqlite"}
_cache: dict[str, SqlAlchemyAdapter] = {}


def get_adapter(kind: str, dsn: str) -> SqlAlchemyAdapter:
    cls = ADAPTERS.get(kind)
    if cls is None:
        raise ValidationFailed(f"Unsupported database kind {kind}")
    if not dsn.startswith(_PREFIX[kind]):
        dsn = _PREFIX[kind] + dsn.split("://", 1)[-1]
    if dsn not in _cache:
        _cache[dsn] = cls(dsn)
    return _cache[dsn]
