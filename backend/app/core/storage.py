"""Object storage port. Objects are Fernet-encrypted before they leave the process."""

import asyncio
import re
from pathlib import Path
from typing import Any, Protocol

from app.core.config import get_settings
from app.core.crypto import decrypt, encrypt
from app.core.errors import PolicyViolation, ProviderUnconfigured


class ObjectStore(Protocol):
    async def put(self, key: str, data: bytes) -> None: ...
    async def get(self, key: str) -> bytes: ...
    async def delete(self, key: str) -> None: ...


class LocalObjectStore:
    def __init__(self, root: Path):
        self.root = root

    def _path(self, key: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9/_.\-]+", key) or ".." in key:
            raise PolicyViolation("Invalid object key")
        return self.root / key

    async def put(self, key: str, data: bytes) -> None:
        path = self._path(key)

        def write() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(encrypt(data))

        await asyncio.to_thread(write)

    async def get(self, key: str) -> bytes:
        return decrypt(await asyncio.to_thread(self._path(key).read_bytes))

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self._path(key).unlink, True)


class S3ObjectStore:
    def __init__(self) -> None:
        try:
            import boto3
        except ImportError as exc:
            raise ProviderUnconfigured("S3 storage needs boto3: pip install -r requirements-ml.txt") from exc
        s = get_settings()
        self.bucket = s.s3_bucket
        self.client: Any = boto3.client(
            "s3", endpoint_url=s.s3_endpoint or None, aws_access_key_id=s.s3_access_key,
            aws_secret_access_key=s.s3_secret_key,
        )

    async def put(self, key: str, data: bytes) -> None:
        await asyncio.to_thread(self.client.put_object, Bucket=self.bucket, Key=key, Body=encrypt(data))

    async def get(self, key: str) -> bytes:
        obj = await asyncio.to_thread(self.client.get_object, Bucket=self.bucket, Key=key)
        return decrypt(await asyncio.to_thread(obj["Body"].read))

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self.client.delete_object, Bucket=self.bucket, Key=key)


def get_store() -> ObjectStore:
    s = get_settings()
    return S3ObjectStore() if s.s3_configured else LocalObjectStore(s.object_dir)
