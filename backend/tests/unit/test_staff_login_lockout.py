"""Chunk 21.2 (spec 4.2): login lockout with Redis down (in-memory fallback,
fake clock): 5 failures per email+IP lock the pair for 15 minutes, other
pairs are unaffected, the lock expires; reset requests are limited."""

from typing import Any, cast

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.staff_auth import hash_password
from backend.db import staff_repository
from backend.db.models import StaffRole, StaffUser
from backend.services import staff_auth_service as svc

DB = cast(AsyncSession, object())  # repository calls are faked below


class DownRedis:
    def __getattr__(self, _name: str) -> Any:
        async def fail(*_args: Any, **_kwargs: Any) -> Any:
            raise RedisConnectionError("down")

        return fail


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fake = Clock()
    monkeypatch.setattr(svc, "_now", fake)
    monkeypatch.setattr(svc, "get_redis_client", lambda: DownRedis())
    svc.reset_memory_fallback()
    return fake


@pytest.fixture
def user(monkeypatch: pytest.MonkeyPatch) -> StaffUser:
    staff = StaffUser(
        email="a@example.com",
        name="A",
        password_hash=hash_password("right-password"),
        role=StaffRole.AGENT,
        is_active=True,
    )

    async def by_email(_db: Any, email: str) -> StaffUser | None:
        return staff if email.lower() == staff.email else None

    async def noop(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(staff_repository, "get_staff_user_by_email", by_email)
    monkeypatch.setattr(staff_repository, "set_last_login", noop)
    monkeypatch.setattr(staff_repository, "set_password_hash", noop)
    return staff


@pytest.mark.asyncio
async def test_lockout_works_with_redis_down_and_expires(clock: Clock, user: StaffUser, caplog):
    for _ in range(5):
        with pytest.raises(svc.InvalidCredentials):
            await svc.login(DB, "a@example.com", "wrong", "1.2.3.4")
    with pytest.raises(svc.LoginLocked) as locked:
        await svc.login(DB, "a@example.com", "right-password", "1.2.3.4")
    assert locked.value.retry_after_seconds == 15 * 60
    assert "in-memory fallback" in caplog.text

    # A different IP for the same email is a different pair.
    assert await svc.login(DB, "a@example.com", "right-password", "5.6.7.8") is user

    clock.now += 15 * 60 + 1
    assert await svc.login(DB, "A@Example.com", "right-password", "1.2.3.4") is user


@pytest.mark.asyncio
async def test_failures_outside_the_window_do_not_accumulate(clock: Clock, user: StaffUser):
    for _ in range(4):
        with pytest.raises(svc.InvalidCredentials):
            await svc.login(DB, "a@example.com", "wrong", "1.2.3.4")
    clock.now += 15 * 60 + 1
    with pytest.raises(svc.InvalidCredentials):
        await svc.login(DB, "a@example.com", "wrong", "1.2.3.4")
    assert await svc.login(DB, "a@example.com", "right-password", "1.2.3.4") is user


@pytest.mark.asyncio
async def test_unknown_email_still_counts_toward_the_lock(clock: Clock, user: StaffUser):
    for _ in range(5):
        with pytest.raises(svc.InvalidCredentials):
            await svc.login(DB, "ghost@example.com", "x", "1.2.3.4")
    with pytest.raises(svc.LoginLocked):
        await svc.login(DB, "ghost@example.com", "x", "1.2.3.4")


@pytest.mark.asyncio
async def test_reset_request_limit_with_redis_down(clock: Clock, user: StaffUser, monkeypatch):
    async def fake_issue(*_args: Any, **_kwargs: Any) -> str:
        return "tok"

    monkeypatch.setattr(svc, "issue_token", fake_issue)
    outcomes = [await svc.request_password_reset(DB, "a@example.com") for _ in range(4)]
    assert [o.reason for o, _ in outcomes] == ["issued", "issued", "issued", "rate_limited"]
    assert all(mail is not None for _, mail in outcomes[:3]) and outcomes[3][1] is None


def test_reset_email_is_a_fixed_template_with_the_link(user: StaffUser, monkeypatch):
    mail = svc.build_reset_email(user, "abc123")
    assert mail.to == ["a@example.com"]
    assert "/dashboard/reset-password?token=abc123" in mail.body_text
    assert "30 minutes" in mail.body_text and mail.body_html and "abc123" in mail.body_html


def test_invite_email_names_role_and_inviter(user: StaffUser):
    mail = svc.build_invite_email(user, "tok", "Owner <script>")
    assert "Owner <script>" in mail.body_text and "&lt;script&gt;" in (mail.body_html or "")
    assert "agent" in mail.subject + mail.body_text and "72 hours" in mail.body_text
