import hashlib
import secrets

from cryptography.fernet import Fernet

from app.core.config import get_settings


def _fernet() -> Fernet:
    return Fernet(get_settings().encryption_key.encode())


def encrypt(data: bytes) -> bytes:
    return _fernet().encrypt(data)


def decrypt(data: bytes) -> bytes:
    return _fernet().decrypt(data)


def encrypt_text(text: str) -> str:
    return encrypt(text.encode()).decode()


def decrypt_text(text: str) -> str:
    return decrypt(text.encode()).decode()


def sha256(text: str | bytes) -> str:
    return hashlib.sha256(text.encode() if isinstance(text, str) else text).hexdigest()


def new_token(prefix: str = "", n: int = 32) -> str:
    return prefix + secrets.token_urlsafe(n)
