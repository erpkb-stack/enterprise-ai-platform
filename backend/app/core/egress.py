"""Outbound request guard (SSRF defence)."""

import asyncio
import ipaddress
import socket
from urllib.parse import urlparse

from app.core.config import get_settings
from app.core.errors import PolicyViolation


async def assert_egress_allowed(url: str, extra_allow: list[str] | None = None) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise PolicyViolation("Only http and https URLs are allowed", {"url": url[:200]})
    host = parsed.hostname.lower()
    allow = {h.strip().lower() for h in get_settings().egress_allow_hosts.split(",") if h.strip()}
    allow |= {h.lower() for h in extra_allow or []}
    if host in allow:
        return
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise PolicyViolation(f"Cannot resolve host {host}") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise PolicyViolation("Destination resolves to a non-public address", {"host": host})
