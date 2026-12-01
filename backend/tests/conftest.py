"""Integration fixtures: a real PostgreSQL database (eiaop_test), real Redis, a real MCP server process, and the
rule-based test engine in place of a language model."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ |= {"POSTGRES_DB": "eiaop_test", "EMBEDDING_MODEL": "test-embed", "DEFAULT_CHAT_MODEL": "test-engine",
               "MCP_DEMO_URL": "http://127.0.0.1:8499/mcp", "SEED_ADMIN_PASSWORD": "Test-Passw0rd-123", "OBJECT_DIR": "/tmp/eiaop-test-objects",
               "RATE_LIMIT_PER_MINUTE": "100000", "LOG_LEVEL": "ERROR", "MCP_DEMO_TOKEN": "test-mcp-token",
               "OLLAMA_BASE_URL": "http://127.0.0.1:9"}  # nothing listens here: unit tests must not reach a real model
for key in ("DATABASE_URL", "SYSTEM_DATABASE_URL"):
    os.environ.pop(key, None)

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402

from app.core.config import get_settings  # noqa: E402

PASSWORD = "Test-Passw0rd-123"


@pytest.fixture(scope="session")
def database() -> None:
    """Rebuild the schema through the real migrations, so migrations are tested too."""
    import asyncio

    import asyncpg

    s = get_settings()

    async def reset() -> None:
        conn = await asyncpg.connect(s.system_database_url.replace("+asyncpg", ""))
        await conn.execute("DROP SCHEMA IF EXISTS public CASCADE; DROP SCHEMA IF EXISTS langgraph CASCADE; CREATE SCHEMA public; "
                           "CREATE EXTENSION IF NOT EXISTS vector; GRANT CONNECT ON DATABASE eiaop_test TO eiaop_app")
        await conn.close()

    asyncio.run(reset())
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, check=True, env=os.environ.copy())


@pytest.fixture(scope="session")
def mcp_server(tmp_path_factory: pytest.TempPathFactory):
    env = {**os.environ, "MCP_PORT": "8499", "MCP_DB": str(tmp_path_factory.mktemp("mcp") / "p.db")}
    proc = subprocess.Popen([sys.executable, "-m", "mcp_servers.projects_server"], cwd=ROOT, env=env)
    for _ in range(120):
        try:
            socket.create_connection(("127.0.0.1", 8499), 0.3).close()
            break
        except OSError:
            time.sleep(0.25)
    else:
        raise RuntimeError("MCP server did not start")
    yield "http://127.0.0.1:8499/mcp"
    proc.terminate()
    proc.wait(10)


@pytest_asyncio.fixture(scope="session")
async def client(database):
    from app.main import app

    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test", timeout=60) as c:
        yield c
    from app.core.redis import close_redis
    from app.database.session import dispose_engines

    await close_redis()
    await dispose_engines()


class Tenant:
    def __init__(self, client: AsyncClient, token: str, principal):
        self.c, self.token, self.p = client, token, principal
        self.h = {"Authorization": f"Bearer {token}"}

    async def call(self, method: str, path: str, expect: int | None = None, **kw):
        r = await self.c.request(method, f"/api/v1{path}", headers={**self.h, **kw.pop("headers", {})}, **kw)
        if expect is not None:
            assert r.status_code == expect, f"{method} {path} -> {r.status_code}: {r.text[:400]}"
        return r

    async def data(self, method: str, path: str, **kw):
        r = await self.call(method, path, **kw)
        assert r.status_code < 300, f"{method} {path} -> {r.status_code}: {r.text[:400]}"
        return r.json()["data"]


async def make_tenant(client: AsyncClient, name: str | None = None) -> Tenant:
    from app.security.auth import authenticate_bearer

    tag = uuid.uuid4().hex[:8]
    r = await client.post("/api/v1/auth/register", json={"organization": name or f"Org {tag}", "name": "Admin",
                                                         "email": f"admin-{tag}@example.com", "password": PASSWORD})
    assert r.status_code == 201, r.text
    token = r.json()["data"]["access_token"]
    p, _ = await authenticate_bearer(token)
    return Tenant(client, token, p)


async def member(t: Tenant, role: str) -> Tenant:
    from app.security.auth import authenticate_bearer

    roles = {r["name"]: r["id"] for r in await t.data("GET", "/roles")}
    email = f"u-{uuid.uuid4().hex[:8]}@example.com"
    await t.data("POST", "/users", json={"email": email, "name": role, "password": PASSWORD, "role_ids": [roles[role]]})
    r = await t.c.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    token = r.json()["data"]["access_token"]
    p, _ = await authenticate_bearer(token)
    return Tenant(t.c, token, p)


@pytest_asyncio.fixture(scope="session")
async def tenant(client) -> Tenant:
    return await make_tenant(client)


@pytest_asyncio.fixture(scope="session")
async def other(client) -> Tenant:
    return await make_tenant(client)


async def drain(limit: int = 200) -> int:
    """Run queued jobs in-process until the queue is empty."""
    from app.workers import queue
    from app.workers.main import process

    n = 0
    while n < limit and (job := await queue.claim()):
        await process(job)
        n += 1
    return n


def agent_body(name: str, **cfg):
    return {"name": name, "config": {"instructions": "Answer briefly.", "model_settings": {"model": "test-engine"},
                                     "context_config": {"retrieval": "never"}, "memory_config": {"enabled": False}, **cfg}}
