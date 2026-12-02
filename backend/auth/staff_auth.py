"""Staff dashboard authentication (spec 4, 4.2, 4.3, 18.5).

- Passwords: argon2id (argon2-cffi defaults), minimum 10 characters.
- Session: HS256 JWT signed with STAFF_JWT_SECRET, carried in an httpOnly,
  SameSite=Lax cookie (Secure in production), TTL STAFF_SESSION_TTL_HOURS.
  The dashboard reaches the API through Next.js rewrites, so the cookie is
  first-party (spec 4.3).
- CSRF: SameSite=Lax plus a required `X-Requested-With: dashboard` header on
  every state-changing request (spec 18.5), enforced inside require_staff so
  no staff route can forget it.
- Authorization is server-side on every route: `require_staff` /
  `require_admin` (CLAUDE.md §5 rule 14). The role and active flag come from
  the database on each request, not from the token, so a deactivation or role
  change takes effect immediately.

Nothing here logs or returns a password, hash or token.
"""

import hashlib
import hmac
import logging
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Annotated

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.errors import ApiError
from backend.config import get_settings
from backend.db import staff_repository
from backend.db.connection import get_db
from backend.db.models import StaffRole

logger = logging.getLogger(__name__)

STAFF_COOKIE_NAME = "staff_session"
CSRF_HEADER = "X-Requested-With"
CSRF_HEADER_VALUE = "dashboard"
MIN_PASSWORD_LENGTH = 10
# Bounds argon2 work on hostile input; far above any real passphrase.
MAX_PASSWORD_LENGTH = 256
JWT_ALGORITHM = "HS256"
_TOKEN_TYPE = "staff"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

_hasher = PasswordHasher()  # argon2id with the library's current defaults


class WeakPasswordError(ValueError):
    """The password does not meet the policy (spec 4.2)."""


class InvalidStaffToken(Exception):
    """Missing, malformed, expired, or wrongly signed staff session token."""


@dataclass(frozen=True)
class StaffClaims:
    user_id: uuid.UUID
    expires_at: datetime
    session_version: str


@dataclass(frozen=True)
class StaffPrincipal:
    """The authenticated staff member for a request (never the ORM row)."""

    id: uuid.UUID
    email: str
    name: str
    role: StaffRole

    @property
    def is_admin(self) -> bool:
        return self.role == StaffRole.ADMIN


# --- passwords --------------------------------------------------------------


def validate_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise WeakPasswordError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise WeakPasswordError(f"Password must be at most {MAX_PASSWORD_LENGTH} characters.")


def hash_password(password: str) -> str:
    validate_password(password)
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    if len(password) > MAX_PASSWORD_LENGTH:
        return False
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def password_needs_rehash(password_hash: str) -> bool:
    try:
        return _hasher.check_needs_rehash(password_hash)
    except InvalidHashError:
        return True


# --- session tokens -----------------------------------------------------------


@lru_cache(maxsize=1)
def _dev_secret() -> str:
    logger.warning("staff_jwt_secret_unset: using a random per-process secret (development only)")
    return secrets.token_hex(32)


def _signing_secret() -> str:
    settings = get_settings()
    if settings.staff_jwt_secret:
        return settings.staff_jwt_secret
    if settings.is_production:  # validate_required_secrets refuses this at startup too
        raise RuntimeError("STAFF_JWT_SECRET is not set")
    return _dev_secret()


def session_version(password_hash: str) -> str:
    """Bound into every token: changing or resetting the password changes it,
    which ends all other sessions (spec 4.2 reset/change semantics)."""
    return hashlib.sha256(password_hash.encode()).hexdigest()[:16]


def create_session_token(user_id: uuid.UUID, password_hash: str, now: datetime | None = None) -> tuple[str, datetime]:
    settings = get_settings()
    issued = now or datetime.now(UTC)
    expires_at = issued + timedelta(hours=settings.staff_session_ttl_hours)
    claims = {
        "sub": str(user_id),
        "tid": settings.tenant_id,
        "typ": _TOKEN_TYPE,
        "sv": session_version(password_hash),
        "iat": int(issued.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    return jwt.encode(claims, _signing_secret(), algorithm=JWT_ALGORITHM), expires_at


def decode_session_token(token: str) -> StaffClaims:
    try:
        claims = jwt.decode(
            token,
            _signing_secret(),
            algorithms=[JWT_ALGORITHM],
            options={"require": ["sub", "exp", "iat", "tid", "typ", "sv"]},
        )
    except jwt.PyJWTError as exc:
        raise InvalidStaffToken(type(exc).__name__) from exc
    if claims.get("typ") != _TOKEN_TYPE or claims.get("tid") != get_settings().tenant_id:
        raise InvalidStaffToken("wrong token type or tenant")
    try:
        user_id = uuid.UUID(str(claims["sub"]))
    except ValueError as exc:
        raise InvalidStaffToken("bad subject") from exc
    return StaffClaims(
        user_id=user_id,
        expires_at=datetime.fromtimestamp(claims["exp"], UTC),
        session_version=str(claims["sv"]),
    )


def set_session_cookie(response: Response, token: str, expires_at: datetime) -> None:
    response.set_cookie(
        STAFF_COOKIE_NAME,
        token,
        max_age=max(int((expires_at - datetime.now(UTC)).total_seconds()), 0),
        httponly=True,
        secure=get_settings().is_production,
        samesite="lax",
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(
        STAFF_COOKIE_NAME, httponly=True, secure=get_settings().is_production, samesite="lax", path="/"
    )


# --- FastAPI dependencies -------------------------------------------------------


def _unauthorized() -> ApiError:
    return ApiError(401, "UNAUTHORIZED", "Please sign in.")


async def require_staff(request: Request, db: Annotated[AsyncSession, Depends(get_db)]) -> StaffPrincipal:
    """Any active staff member. Also enforces the CSRF header on mutations."""
    token = request.cookies.get(STAFF_COOKIE_NAME)
    if not token:
        raise _unauthorized()
    try:
        claims = decode_session_token(token)
    except InvalidStaffToken:
        raise _unauthorized() from None
    user = await staff_repository.get_staff_user_by_id(db, claims.user_id)
    if user is None or not user.is_active:
        raise _unauthorized()
    if not hmac.compare_digest(claims.session_version, session_version(user.password_hash)):
        raise _unauthorized()  # password changed since this token was issued
    if request.method not in _SAFE_METHODS and request.headers.get(CSRF_HEADER) != CSRF_HEADER_VALUE:
        raise ApiError(403, "CSRF_HEADER_MISSING", "This request is missing a required header.")
    return StaffPrincipal(id=user.id, email=user.email, name=user.name, role=user.role)


async def require_admin(staff: Annotated[StaffPrincipal, Depends(require_staff)]) -> StaffPrincipal:
    if not staff.is_admin:
        raise ApiError(403, "FORBIDDEN", "Only an admin can do this.")
    return staff


StaffDep = Annotated[StaffPrincipal, Depends(require_staff)]
AdminDep = Annotated[StaffPrincipal, Depends(require_admin)]
