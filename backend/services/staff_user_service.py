"""Admin user management (spec 4.2, 18.2): list, invite, change role,
activate/deactivate, rename.

- Invite: the user is created with an unusable random password and gets a
  72-hour set-password link by email (fixed `staff_invite` template). The
  link is a reset token, so the normal reset-confirm page sets the password.
- The last active admin can't be demoted or deactivated (that would lock the
  team out of user management).
- Deactivation takes effect at once: require_staff reads is_active per request.
"""

import logging
import secrets
import uuid
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.staff_auth import hash_password
from backend.db import staff_repository
from backend.db.models import StaffRole, StaffUser
from backend.notifications.email import OutgoingEmail
from backend.services import staff_auth_service

logger = logging.getLogger(__name__)


class StaffUserExists(Exception):
    pass


class StaffUserNotFound(Exception):
    pass


class LastAdmin(Exception):
    pass


@dataclass(frozen=True)
class StaffUserChanges:
    name: str | None = None
    role: StaffRole | None = None
    is_active: bool | None = None


async def list_users(db: AsyncSession) -> list[StaffUser]:
    return await staff_repository.list_staff_users(db)


async def invite(
    db: AsyncSession, email: str, name: str, role: StaffRole, inviter_name: str
) -> tuple[StaffUser, OutgoingEmail]:
    """Returns the new user and the invite email to send after the response."""
    if await staff_repository.get_staff_user_by_email(db, email) is not None:
        raise StaffUserExists()
    # Unusable until the invite link sets a real password.
    unusable = hash_password(secrets.token_urlsafe(48)[:64])
    try:
        user = await staff_repository.create_staff_user(db, email, name, unusable, role)
    except IntegrityError:
        await db.rollback()
        raise StaffUserExists() from None
    token = await staff_auth_service.issue_token(db, user.id, timedelta(hours=staff_auth_service.INVITE_TOKEN_HOURS))
    logger.info("staff_user_invited: user=%s role=%s", user.id, role.value)
    return user, staff_auth_service.build_invite_email(user, token, inviter_name)


async def update(db: AsyncSession, user_id: uuid.UUID, changes: StaffUserChanges) -> StaffUser:
    user = await staff_repository.get_staff_user_by_id(db, user_id)
    if user is None:
        raise StaffUserNotFound()
    removes_admin = (
        user.role == StaffRole.ADMIN
        and user.is_active
        and ((changes.role is not None and changes.role != StaffRole.ADMIN) or changes.is_active is False)
    )
    if removes_admin and await staff_repository.count_active_admins(db) <= 1:
        raise LastAdmin()
    if changes.name is not None:
        user.name = changes.name.strip()
    if changes.role is not None:
        user.role = changes.role
    if changes.is_active is not None:
        user.is_active = changes.is_active
    await db.commit()
    await db.refresh(user)
    logger.info("staff_user_updated: user=%s role=%s active=%s", user.id, user.role.value, user.is_active)
    return user
