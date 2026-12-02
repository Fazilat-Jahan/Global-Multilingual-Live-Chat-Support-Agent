"""Admin user management (spec 4.2, 18.2): GET/POST /api/staff/users,
PATCH /api/staff/users/{id}. Admin only."""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.errors import ApiError
from backend.auth.staff_auth import AdminDep
from backend.db.connection import get_db
from backend.db.models import StaffRole, StaffUser
from backend.services import staff_auth_service, staff_user_service
from backend.services.staff_user_service import LastAdmin, StaffUserChanges, StaffUserExists, StaffUserNotFound

router = APIRouter(prefix="/api/staff/users", tags=["staff-users"])
DbDep = Annotated[AsyncSession, Depends(get_db)]


class StaffUserOut(BaseModel):
    id: str
    email: str
    name: str
    role: str
    is_active: bool
    last_login_at: datetime | None
    created_at: datetime

    @classmethod
    def of(cls, user: StaffUser) -> "StaffUserOut":
        return cls(
            id=str(user.id),
            email=user.email,
            name=user.name,
            role=user.role.value,
            is_active=user.is_active,
            last_login_at=user.last_login_at,
            created_at=user.created_at,
        )


class InviteIn(BaseModel):
    email: EmailStr
    name: str = Field(default="", max_length=200)
    role: StaffRole = StaffRole.AGENT


class UserPatchIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    role: StaffRole | None = None
    is_active: bool | None = None

    model_config = {"extra": "forbid"}


@router.get("")
async def list_users(admin: AdminDep, db: DbDep) -> list[StaffUserOut]:
    return [StaffUserOut.of(user) for user in await staff_user_service.list_users(db)]


@router.post("", status_code=201)
async def invite_user(body: InviteIn, admin: AdminDep, db: DbDep, background: BackgroundTasks) -> StaffUserOut:
    try:
        user, email = await staff_user_service.invite(db, body.email, body.name, body.role, admin.name or admin.email)
    except StaffUserExists:
        raise ApiError(409, "STAFF_USER_EXISTS", "A staff user with that email already exists.") from None
    background.add_task(staff_auth_service.send_staff_email, email, "staff invite")
    return StaffUserOut.of(user)


@router.patch("/{user_id}")
async def update_user(user_id: uuid.UUID, body: UserPatchIn, admin: AdminDep, db: DbDep) -> StaffUserOut:
    try:
        user = await staff_user_service.update(
            db, user_id, StaffUserChanges(name=body.name, role=body.role, is_active=body.is_active)
        )
    except StaffUserNotFound:
        raise ApiError(404, "STAFF_USER_NOT_FOUND", "Staff user not found.") from None
    except LastAdmin:
        raise ApiError(409, "LAST_ADMIN", "There must be at least one active admin.") from None
    return StaffUserOut.of(user)
