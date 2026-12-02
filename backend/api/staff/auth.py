"""Staff auth endpoints (spec 4.2, 18.2): login, logout, me, update me,
password reset request/confirm. Route -> service -> repository.

Every POST/PATCH here requires `X-Requested-With: dashboard` (spec 18.5);
for authenticated routes require_staff enforces it, for login/logout/reset
(no session yet) `_require_csrf_header` does. Responses never contain the
password hash or the token.
"""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.errors import ApiError
from backend.auth.staff_auth import (
    CSRF_HEADER,
    CSRF_HEADER_VALUE,
    MAX_PASSWORD_LENGTH,
    StaffDep,
    WeakPasswordError,
    clear_session_cookie,
    create_session_token,
    set_session_cookie,
)
from backend.db import staff_repository
from backend.db.connection import get_db
from backend.db.models import StaffUser
from backend.services import staff_auth_service
from backend.services.staff_auth_service import InvalidCredentials, InvalidResetToken, LoginLocked

router = APIRouter(prefix="/api/staff/auth", tags=["staff-auth"])
DbDep = Annotated[AsyncSession, Depends(get_db)]


def _require_csrf_header(request: Request) -> None:
    if request.headers.get(CSRF_HEADER) != CSRF_HEADER_VALUE:
        raise ApiError(403, "CSRF_HEADER_MISSING", "This request is missing a required header.")


CsrfDep = Depends(_require_csrf_header)


class StaffOut(BaseModel):
    id: str
    email: str
    name: str
    role: str
    last_login_at: datetime | None

    @classmethod
    def of(cls, user: StaffUser) -> "StaffOut":
        return cls(
            id=str(user.id), email=user.email, name=user.name, role=user.role.value, last_login_at=user.last_login_at
        )


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)


class UpdateMeIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    current_password: str | None = Field(default=None, max_length=MAX_PASSWORD_LENGTH)
    new_password: str | None = Field(default=None, max_length=MAX_PASSWORD_LENGTH)


class ResetRequestIn(BaseModel):
    email: EmailStr


class ResetConfirmIn(BaseModel):
    token: str = Field(min_length=16, max_length=128)
    new_password: str = Field(max_length=MAX_PASSWORD_LENGTH)


def _issue_cookie(response: Response, user: StaffUser) -> None:
    token, expires_at = create_session_token(user.id, user.password_hash)
    set_session_cookie(response, token, expires_at)


@router.post("/login", dependencies=[CsrfDep])
async def login(body: LoginIn, request: Request, response: Response, db: DbDep) -> StaffOut:
    client_ip = request.client.host if request.client else "unknown"
    try:
        user = await staff_auth_service.login(db, body.email, body.password, client_ip)
    except LoginLocked as exc:
        raise ApiError(
            429,
            "LOGIN_LOCKED",
            "Too many failed sign-in attempts. Try again later.",
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from None
    except InvalidCredentials:
        raise ApiError(401, "INVALID_CREDENTIALS", "Email or password is incorrect.") from None
    _issue_cookie(response, user)
    return StaffOut.of(user)


@router.post("/logout", status_code=204, dependencies=[CsrfDep])
async def logout(response: Response) -> None:
    """Works with or without a valid session (an expired cookie is cleared too)."""
    clear_session_cookie(response)


async def _current_user(db: AsyncSession, staff_id: uuid.UUID) -> StaffUser:
    user = await staff_repository.get_staff_user_by_id(db, staff_id)
    if user is None:  # deleted between the auth check and here
        raise ApiError(401, "UNAUTHORIZED", "Please sign in.")
    return user


@router.get("/me")
async def me(staff: StaffDep, db: DbDep) -> StaffOut:
    return StaffOut.of(await _current_user(db, staff.id))


@router.patch("/me")
async def update_me(body: UpdateMeIn, staff: StaffDep, db: DbDep, response: Response) -> StaffOut:
    user = await _current_user(db, staff.id)
    if body.new_password is not None:
        if not body.current_password:
            raise ApiError(422, "CURRENT_PASSWORD_REQUIRED", "Enter your current password to set a new one.")
        try:
            user.password_hash = await staff_auth_service.change_password(
                db, user, body.current_password, body.new_password
            )
        except InvalidCredentials:
            raise ApiError(403, "INVALID_CURRENT_PASSWORD", "Your current password is incorrect.") from None
        except WeakPasswordError as exc:
            raise ApiError(422, "WEAK_PASSWORD", str(exc)) from None
        _issue_cookie(response, user)  # this session continues; all others end
    if body.name is not None:
        await staff_repository.set_name(db, user.id, body.name)
        user.name = body.name.strip()
    return StaffOut.of(user)


@router.post("/password-reset/request", status_code=202, dependencies=[CsrfDep])
async def request_password_reset(body: ResetRequestIn, db: DbDep, background: BackgroundTasks) -> dict[str, str]:
    _outcome, email = await staff_auth_service.request_password_reset(db, body.email)
    if email is not None:
        background.add_task(staff_auth_service.send_staff_email, email, "staff password reset")
    return {"status": "accepted", "message": "If an account exists for that email, a reset link has been sent."}


@router.post("/password-reset/confirm", dependencies=[CsrfDep])
async def confirm_password_reset(body: ResetConfirmIn, db: DbDep) -> dict[str, str]:
    try:
        await staff_auth_service.confirm_password_reset(db, body.token, body.new_password)
    except WeakPasswordError as exc:
        raise ApiError(422, "WEAK_PASSWORD", str(exc)) from None
    except InvalidResetToken:
        raise ApiError(400, "INVALID_RESET_TOKEN", "This reset link is invalid or has expired.") from None
    return {"status": "password_reset"}
