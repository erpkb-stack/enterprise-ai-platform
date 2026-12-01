from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import decrypt_text, encrypt_text
from app.database.models import Secret


async def put_secret(db: AsyncSession, org_id: str, name: str, value: str) -> None:
    row = await db.scalar(select(Secret).where(Secret.organization_id == org_id, Secret.name == name))
    if row:
        row.ciphertext = encrypt_text(value)
    else:
        db.add(Secret(organization_id=org_id, name=name, ciphertext=encrypt_text(value)))
    await db.flush()


async def get_secret(db: AsyncSession, org_id: str, name: str | None) -> str | None:
    if not name:
        return None
    row = await db.scalar(select(Secret).where(Secret.organization_id == org_id, Secret.name == name))
    return decrypt_text(row.ciphertext) if row else None
