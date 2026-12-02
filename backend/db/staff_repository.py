"""Staff user queries (spec 4.2, 11.1). Every query filters by tenant_id
(CLAUDE.md §5 rule 10); never db.get(). Emails are stored lowercased."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import get_settings
from backend.db.models import StaffRole, StaffUser

_settings = get_settings()


def normalize_email(email: str) -> str:
    return email.strip().lower()


async def get_staff_user_by_id(db: AsyncSession, staff_user_id: uuid.UUID) -> StaffUser | None:
    result = await db.execute(
        select(StaffUser).where(StaffUser.id == staff_user_id, StaffUser.tenant_id == _settings.tenant_id)
    )
    return result.scalar_one_or_none()


async def get_staff_user_by_email(db: AsyncSession, email: str) -> StaffUser | None:
    result = await db.execute(
        select(StaffUser).where(StaffUser.email == normalize_email(email), StaffUser.tenant_id == _settings.tenant_id)
    )
    return result.scalar_one_or_none()


async def create_staff_user(db: AsyncSession, email: str, name: str, password_hash: str, role: StaffRole) -> StaffUser:
    user = StaffUser(
        tenant_id=_settings.tenant_id,
        email=normalize_email(email),
        name=name.strip(),
        password_hash=password_hash,
        role=role,
        is_active=True,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user
