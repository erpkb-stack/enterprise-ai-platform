"""The shared demo account: its password is printed on the sign-in page, so nobody may lock the others out of it."""

from __future__ import annotations

from app.core.config import get_settings
from app.core.errors import PermissionDenied


def enabled() -> bool:
    return bool(get_settings().demo_password)


def is_demo(email: str | None) -> bool:
    return enabled() and (email or "").strip().lower() == get_settings().demo_email.lower()


def refuse(email: str | None) -> None:
    if is_demo(email):
        raise PermissionDenied("The shared demo account cannot change passwords, two-step verification or API keys")
