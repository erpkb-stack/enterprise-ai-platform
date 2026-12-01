"""MCP client over Streamable HTTP, built on the official SDK.

A session is opened per operation. That costs one handshake but means no shared session can leak state between
tenants, and a hung server affects only its caller. stdio servers are intentionally unsupported: accepting a command
line from tenant configuration would be remote code execution.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.core.egress import assert_egress_allowed
from app.core.errors import AppError, OperationTimeout, ProviderError, Unauthenticated


def _flatten(exc: BaseException) -> BaseException:
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


@asynccontextmanager
async def mcp_session(url: str, token: str | None, timeout: float = 15) -> AsyncIterator[tuple[ClientSession, Any]]:
    await assert_egress_allowed(url)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with (httpx.AsyncClient(headers=headers, timeout=httpx.Timeout(timeout, read=60)) as http,
                streamable_http_client(url, http_client=http) as (read, write, _),
                ClientSession(read, write) as session):
        init = await asyncio.wait_for(session.initialize(), timeout)
        yield session, init


async def with_session(url: str, token: str | None, fn: Any, timeout: float = 15) -> Any:
    """Run `fn(session, init)` mapping every transport failure onto the platform's error taxonomy."""
    try:
        async with asyncio.timeout(timeout + 5):
            async with mcp_session(url, token, timeout) as (session, init):
                return await fn(session, init)
    except AppError:
        raise
    except TimeoutError as exc:
        raise OperationTimeout("MCP server timed out") from exc
    except BaseException as exc:
        root = _flatten(exc)
        if isinstance(root, asyncio.CancelledError | KeyboardInterrupt):
            raise
        if isinstance(root, AppError):
            raise root from exc
        if isinstance(root, httpx.HTTPStatusError) and root.response.status_code in (401, 403):
            raise Unauthenticated("The MCP server rejected the credentials") from exc
        raise ProviderError(f"MCP connection failed: {type(root).__name__}: {str(root)[:160]}") from exc
