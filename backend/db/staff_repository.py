"""Staff user queries (spec 4.2, 11.1). Every query filters by tenant_id
(CLAUDE.md §5 rule 10); never db.get(). Emails are stored lowercased."""

import uuid
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import get_settings
from backend.db.models import PasswordResetToken, StaffRole, StaffUser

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


async def set_last_login(db: AsyncSession, staff_user_id: uuid.UUID, when: datetime) -> None:
    await db.execute(
        update(StaffUser)
        .where(StaffUser.id == staff_user_id, StaffUser.tenant_id == _settings.tenant_id)
        .values(last_login_at=when)
    )
    await db.commit()


async def set_password_hash(db: AsyncSession, staff_user_id: uuid.UUID, password_hash: str) -> None:
    await db.execute(
        update(StaffUser)
        .where(StaffUser.id == staff_user_id, StaffUser.tenant_id == _settings.tenant_id)
        .values(password_hash=password_hash)
    )
    await db.commit()


async def set_name(db: AsyncSession, staff_user_id: uuid.UUID, name: str) -> None:
    await db.execute(
        update(StaffUser)
        .where(StaffUser.id == staff_user_id, StaffUser.tenant_id == _settings.tenant_id)
        .values(name=name.strip())
    )
    await db.commit()


async def create_reset_token(
    db: AsyncSession, staff_user_id: uuid.UUID, token_hash: str, expires_at: datetime, now: datetime
) -> None:
    """Stores a new token and voids the user's earlier unused ones (only the
    latest emailed link works)."""
    await db.execute(
        update(PasswordResetToken)
        .where(
            PasswordResetToken.staff_user_id == staff_user_id,
            PasswordResetToken.tenant_id == _settings.tenant_id,
            PasswordResetToken.used_at.is_(None),
        )
        .values(used_at=now)
    )
    db.add(
        PasswordResetToken(
            tenant_id=_settings.tenant_id, staff_user_id=staff_user_id, token_hash=token_hash, expires_at=expires_at
        )
    )
    await db.commit()


async def consume_reset_token(db: AsyncSession, token_hash: str, now: datetime) -> uuid.UUID | None:
    """Atomically marks an unused, unexpired token used; returns its staff
    user id, or None. A concurrent second use gets None (single use)."""
    result = await db.execute(
        update(PasswordResetToken)
        .where(
            PasswordResetToken.token_hash == token_hash,
            PasswordResetToken.tenant_id == _settings.tenant_id,
            PasswordResetToken.used_at.is_(None),
            PasswordResetToken.expires_at > now,
        )
        .values(used_at=now)
        .returning(PasswordResetToken.staff_user_id)
    )
    staff_user_id = result.scalar_one_or_none()
    await db.commit()
    return staff_user_id


async def list_staff_users(db: AsyncSession) -> list[StaffUser]:
    result = await db.execute(
        select(StaffUser).where(StaffUser.tenant_id == _settings.tenant_id).order_by(StaffUser.created_at)
    )
    return list(result.scalars().all())


async def count_active_admins(db: AsyncSession) -> int:
    result = await db.execute(
        select(func.count(StaffUser.id)).where(
            StaffUser.tenant_id == _settings.tenant_id,
            StaffUser.role == StaffRole.ADMIN,
            StaffUser.is_active.is_(True),
        )
    )
    return int(result.scalar_one() or 0)
