"""Staff authentication business rules (spec 4.2).

- Login lockout: 5 failed attempts per (email, IP) within 15 minutes lock
  that pair for 15 minutes. Counters live in Redis (tenant-prefixed, the
  email hashed so no address sits in Redis); if Redis is down an in-memory
  per-process fallback keeps enforcing it (spec 13 pattern).
- Unknown email and wrong password are indistinguishable (same error, same
  argon2 work), and inactive users cannot sign in.
- Password reset: a request always "succeeds" (no account enumeration);
  for an active user a 30-minute single-use token is stored as SHA-256 and
  the raw token is emailed. Confirming sets the new password, consumes the
  token, and (through the session-version claim) ends every other session.
- Invites (used by the admin users API, 21.5) reuse the reset-token table
  with a longer expiry.
"""

import asyncio
import hashlib
import logging
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.staff_auth import hash_password, password_needs_rehash, validate_password, verify_password
from backend.config import get_settings
from backend.db import staff_repository
from backend.db.models import StaffUser
from backend.notifications.email import OutgoingEmail, send_email
from backend.notifications.templates import render
from backend.services.redis_client import get_redis_client

logger = logging.getLogger(__name__)

MAX_FAILED_LOGINS = 5
FAILED_LOGIN_WINDOW_SECONDS = 15 * 60
LOCKOUT_SECONDS = 15 * 60
RESET_TOKEN_MINUTES = 30
INVITE_TOKEN_HOURS = 72
MAX_RESET_REQUESTS_PER_HOUR = 3

_REDIS_ERRORS = (RedisError, OSError, asyncio.TimeoutError)
# A real argon2id hash, so unknown emails cost the same verify work.
_DUMMY_HASH = hash_password("timing-equalizer-not-a-password")

# In-memory fallback: key -> (count, window_expires_at); key -> locked_until.
_memory_failures: dict[str, tuple[int, float]] = {}
_memory_locks: dict[str, float] = {}
_memory_counters: dict[str, tuple[int, float]] = {}

_now = time.time  # injectable clock for tests


class LoginLocked(Exception):
    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("login locked")
        self.retry_after_seconds = retry_after_seconds


class InvalidCredentials(Exception):
    pass


class InvalidResetToken(Exception):
    pass


@dataclass(frozen=True)
class ResetRequestOutcome:
    """Internal only (the API always answers 202)."""

    emailed: bool
    reason: str


def _pair_key(email: str, ip: str) -> str:
    digest = hashlib.sha256(f"{staff_repository.normalize_email(email)}|{ip}".encode()).hexdigest()[:32]
    return f"{get_settings().tenant_id}:staff_login:{digest}"


def reset_memory_fallback() -> None:
    _memory_failures.clear()
    _memory_locks.clear()
    _memory_counters.clear()


# --- lockout ------------------------------------------------------------------


async def _locked_for(key: str) -> int:
    try:
        ttl = await get_redis_client().ttl(f"{key}:lock")
        return max(int(ttl), 0)
    except _REDIS_ERRORS as exc:
        logger.warning("staff_login_lock_redis_unavailable: in-memory fallback (%s)", type(exc).__name__)
        remaining = _memory_locks.get(key, 0.0) - _now()
        return max(int(remaining + 0.999), 0)


async def _record_failure(key: str) -> None:
    try:
        client = get_redis_client()
        count = await client.incr(f"{key}:fails")
        if count == 1:
            await client.expire(f"{key}:fails", FAILED_LOGIN_WINDOW_SECONDS)
        if count >= MAX_FAILED_LOGINS:
            await client.set(f"{key}:lock", "1", ex=LOCKOUT_SECONDS)
            await client.delete(f"{key}:fails")
    except _REDIS_ERRORS as exc:
        logger.warning("staff_login_lock_redis_unavailable: in-memory fallback (%s)", type(exc).__name__)
        now = _now()
        count, expires = _memory_failures.get(key, (0, 0.0))
        if now >= expires:
            count, expires = 0, now + FAILED_LOGIN_WINDOW_SECONDS
        count += 1
        if count >= MAX_FAILED_LOGINS:
            _memory_locks[key] = now + LOCKOUT_SECONDS
            _memory_failures.pop(key, None)
        else:
            _memory_failures[key] = (count, expires)


async def _clear_failures(key: str) -> None:
    try:
        await get_redis_client().delete(f"{key}:fails")
    except _REDIS_ERRORS:
        pass
    _memory_failures.pop(key, None)


async def _within_hourly_limit(key: str, limit: int) -> bool:
    try:
        client = get_redis_client()
        count = await client.incr(key)
        if count == 1:
            await client.expire(key, 3600)
        return int(count) <= limit
    except _REDIS_ERRORS as exc:
        logger.warning("staff_reset_limit_redis_unavailable: in-memory fallback (%s)", type(exc).__name__)
        now = _now()
        count, expires = _memory_counters.get(key, (0, 0.0))
        if now >= expires:
            count, expires = 0, now + 3600
        _memory_counters[key] = (count + 1, expires)
        return count + 1 <= limit


# --- login / password -----------------------------------------------------------------


async def login(db: AsyncSession, email: str, password: str, client_ip: str) -> StaffUser:
    """Returns the user, or raises LoginLocked / InvalidCredentials."""
    key = _pair_key(email, client_ip)
    locked = await _locked_for(key)
    if locked > 0:
        logger.warning("staff_login_locked")
        raise LoginLocked(locked)

    user = await staff_repository.get_staff_user_by_email(db, email)
    valid = verify_password(user.password_hash if user else _DUMMY_HASH, password)
    if user is None or not valid or not user.is_active:
        await _record_failure(key)
        logger.info("staff_login_failed")
        raise InvalidCredentials()

    await _clear_failures(key)
    if password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
        await staff_repository.set_password_hash(db, user.id, user.password_hash)
    now = datetime.now(UTC)
    await staff_repository.set_last_login(db, user.id, now)
    user.last_login_at = now
    logger.info("staff_login_succeeded: user=%s", user.id)
    return user


async def change_password(db: AsyncSession, user: StaffUser, current_password: str, new_password: str) -> str:
    """Returns the new hash. Raises InvalidCredentials / WeakPasswordError."""
    if not verify_password(user.password_hash, current_password):
        raise InvalidCredentials()
    validate_password(new_password)
    new_hash = hash_password(new_password)
    await staff_repository.set_password_hash(db, user.id, new_hash)
    return new_hash


# --- reset / invite tokens --------------------------------------------------------------


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _reset_link(token: str) -> str:
    base = get_settings().dashboard_url.rstrip("/")
    return f"{base}/dashboard/reset-password?token={token}"


async def issue_token(db: AsyncSession, user_id: uuid.UUID, lifetime: timedelta) -> str:
    now = datetime.now(UTC)
    token = secrets.token_urlsafe(32)
    await staff_repository.create_reset_token(db, user_id, _hash_token(token), now + lifetime, now)
    return token


def build_reset_email(user: StaffUser, token: str) -> OutgoingEmail:
    rendered = render(
        "staff_password_reset",
        "en",
        {
            "business_name": get_settings().business_name,
            "name": user.name or user.email,
            "link": _reset_link(token),
            "minutes": str(RESET_TOKEN_MINUTES),
        },
    )
    return OutgoingEmail(
        to=[user.email], subject=rendered.subject, body_text=rendered.body_text, body_html=rendered.body_html
    )


def build_invite_email(user: StaffUser, token: str, inviter_name: str) -> OutgoingEmail:
    rendered = render(
        "staff_invite",
        "en",
        {
            "business_name": get_settings().business_name,
            "name": user.name or user.email,
            "inviter": inviter_name,
            "role": user.role.value,
            "link": _reset_link(token),
            "hours": str(INVITE_TOKEN_HOURS),
        },
    )
    return OutgoingEmail(
        to=[user.email], subject=rendered.subject, body_text=rendered.body_text, body_html=rendered.body_html
    )


async def request_password_reset(db: AsyncSession, email: str) -> tuple[ResetRequestOutcome, OutgoingEmail | None]:
    """Never reveals whether the account exists. Returns the email to send
    after the response (background task), if any."""
    limit_key = f"{get_settings().tenant_id}:staff_reset:{_hash_token(staff_repository.normalize_email(email))[:32]}"
    if not await _within_hourly_limit(limit_key, MAX_RESET_REQUESTS_PER_HOUR):
        return ResetRequestOutcome(False, "rate_limited"), None
    user = await staff_repository.get_staff_user_by_email(db, email)
    if user is None or not user.is_active:
        return ResetRequestOutcome(False, "no_active_user"), None
    token = await issue_token(db, user.id, timedelta(minutes=RESET_TOKEN_MINUTES))
    return ResetRequestOutcome(True, "issued"), build_reset_email(user, token)


async def confirm_password_reset(db: AsyncSession, token: str, new_password: str) -> uuid.UUID:
    """Raises WeakPasswordError (checked first, so a weak password does not
    burn the token) or InvalidResetToken."""
    validate_password(new_password)
    user_id = await staff_repository.consume_reset_token(db, _hash_token(token), datetime.now(UTC))
    if user_id is None:
        raise InvalidResetToken()
    user = await staff_repository.get_staff_user_by_id(db, user_id)
    if user is None or not user.is_active:
        raise InvalidResetToken()
    await staff_repository.set_password_hash(db, user.id, hash_password(new_password))
    logger.info("staff_password_reset_completed: user=%s", user.id)
    return user.id


async def send_staff_email(email: OutgoingEmail, label: str) -> None:
    """Background task wrapper; never raises."""
    await send_email(email, label=label)
