"""Chunk 21.2 against real Postgres + Redis: login (cookie, lockout 5 fails
per email+IP per 15 min), logout, me, update me (name, password change ends
other sessions), password reset request/confirm (no enumeration, 30-minute
single-use token), CSRF header on every POST/PATCH, and no secrets in
responses."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from backend.auth.staff_auth import STAFF_COOKIE_NAME, hash_password
from backend.config import get_settings
from backend.db import staff_repository
from backend.db.connection import get_db
from backend.db.models import StaffRole
from backend.main import app
from backend.notifications.email import OutgoingEmail
from backend.services import staff_auth_service

CSRF = {"X-Requested-With": "dashboard"}
PASSWORD = "first-password-1"


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[OutgoingEmail]:
    outbox: list[OutgoingEmail] = []

    async def capture(email: OutgoingEmail, label: str) -> None:
        outbox.append(email)

    monkeypatch.setattr(staff_auth_service, "send_staff_email", capture)
    return outbox


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, sent) -> Iterator[TestClient]:
    monkeypatch.setattr(get_settings(), "staff_jwt_secret", "j" * 40)
    monkeypatch.setattr(get_settings(), "dashboard_url", "https://dash.example.com")
    staff_auth_service.reset_memory_fallback()
    # Own NullPool engine: no pooled connection crosses event loops (G4).
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def db():
        async with sessions() as session:
            yield session

    app.dependency_overrides[get_db] = db
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.pop(get_db, None)


def _make_user(client: TestClient, role: StaffRole = StaffRole.AGENT, *, active: bool = True) -> str:
    email = f"staff-{uuid.uuid4().hex[:10]}@example.com"

    async def create() -> None:
        engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
        async with async_sessionmaker(engine, class_=AsyncSession)() as db:
            user = await staff_repository.create_staff_user(db, email, "Sam", hash_password(PASSWORD), role)
            if not active:
                user.is_active = False
                await db.commit()
        await engine.dispose()

    assert client.portal is not None
    client.portal.call(create)
    return email


def _login(client: TestClient, email: str, password: str = PASSWORD):
    return client.post("/api/staff/auth/login", json={"email": email, "password": password}, headers=CSRF)


# --- login / logout / me --------------------------------------------------------------


def test_login_sets_an_httponly_cookie_and_returns_the_user_without_secrets(client: TestClient):
    email = _make_user(client)
    response = _login(client, email.upper())
    assert response.status_code == 200
    body = response.json()
    assert body["email"] == email and body["role"] == "agent" and body["last_login_at"]
    assert set(body) == {"id", "email", "name", "role", "last_login_at"}
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(f"{STAFF_COOKIE_NAME}=") and "HttpOnly" in cookie and "SameSite=lax" in cookie
    me = client.get("/api/staff/auth/me")
    assert me.status_code == 200 and me.json()["email"] == email
    assert "argon2" not in me.text and "password" not in me.text


def test_login_requires_the_csrf_header(client: TestClient):
    email = _make_user(client)
    response = client.post("/api/staff/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "CSRF_HEADER_MISSING"


def test_wrong_password_unknown_email_and_inactive_user_get_the_same_401(client: TestClient):
    email = _make_user(client)
    inactive = _make_user(client, active=False)
    for attempt in (
        _login(client, email, "wrong-password"),
        _login(client, "nobody@example.com"),
        _login(client, inactive),
    ):
        assert attempt.status_code == 401
        assert attempt.json() == {
            "error": {"code": "INVALID_CREDENTIALS", "message": "Email or password is incorrect."}
        }


def test_five_failures_lock_the_email_ip_pair_for_fifteen_minutes(client: TestClient):
    email = _make_user(client)
    for _ in range(5):
        assert _login(client, email, "wrong-password").status_code == 401
    locked = _login(client, email)  # even the right password is refused now
    assert locked.status_code == 429
    assert locked.json()["error"]["code"] == "LOGIN_LOCKED"
    assert 14 * 60 < int(locked.headers["retry-after"]) <= 15 * 60
    # Another account from the same IP is not locked.
    assert _login(client, _make_user(client)).status_code == 200


def test_successful_login_resets_the_failure_count(client: TestClient):
    email = _make_user(client)
    for _ in range(4):
        _login(client, email, "wrong-password")
    assert _login(client, email).status_code == 200
    for _ in range(4):
        assert _login(client, email, "wrong-password").status_code == 401
    assert _login(client, email).status_code == 200


def test_logout_clears_the_cookie(client: TestClient):
    _login(client, _make_user(client))
    response = client.post("/api/staff/auth/logout", headers=CSRF)
    assert response.status_code == 204
    assert f'{STAFF_COOKIE_NAME}=""' in response.headers["set-cookie"] or "Max-Age=0" in response.headers["set-cookie"]
    assert client.get("/api/staff/auth/me").status_code == 401


def test_me_requires_a_session(client: TestClient):
    assert client.get("/api/staff/auth/me").status_code == 401


# --- update me --------------------------------------------------------------------------


def test_update_name(client: TestClient):
    _login(client, _make_user(client))
    response = client.patch("/api/staff/auth/me", json={"name": "  Samira  "}, headers=CSRF)
    assert response.status_code == 200 and response.json()["name"] == "Samira"
    assert client.get("/api/staff/auth/me").json()["name"] == "Samira"


def test_update_me_requires_the_csrf_header(client: TestClient):
    _login(client, _make_user(client))
    assert client.patch("/api/staff/auth/me", json={"name": "X"}).status_code == 403


def test_password_change_needs_current_password_and_policy(client: TestClient):
    _login(client, _make_user(client))
    no_current = client.patch("/api/staff/auth/me", json={"new_password": "second-password-2"}, headers=CSRF)
    assert no_current.status_code == 422
    wrong = client.patch(
        "/api/staff/auth/me",
        json={"current_password": "nope-nope-nope", "new_password": "second-password-2"},
        headers=CSRF,
    )
    assert wrong.status_code == 403
    weak = client.patch(
        "/api/staff/auth/me", json={"current_password": PASSWORD, "new_password": "short"}, headers=CSRF
    )
    assert weak.status_code == 422 and weak.json()["error"]["code"] == "WEAK_PASSWORD"


def test_password_change_keeps_this_session_and_ends_others(client: TestClient):
    email = _make_user(client)
    _login(client, email)
    old_cookie = client.cookies.get(STAFF_COOKIE_NAME)
    response = client.patch(
        "/api/staff/auth/me", json={"current_password": PASSWORD, "new_password": "second-password-2"}, headers=CSRF
    )
    assert response.status_code == 200
    assert client.get("/api/staff/auth/me").status_code == 200  # fresh cookie issued
    client.cookies.clear()  # one cookie only: the server-set one has a domain, so two would coexist
    client.cookies.set(STAFF_COOKIE_NAME, old_cookie or "")
    assert client.get("/api/staff/auth/me").status_code == 401  # the other session is gone
    assert _login(client, email).status_code == 401
    assert _login(client, email, "second-password-2").status_code == 200


# --- password reset -----------------------------------------------------------------------


def _token_from(email: OutgoingEmail) -> str:
    link = next(word for word in email.body_text.split() if word.startswith("https://dash.example.com/"))
    return parse_qs(urlsplit(link).query)["token"][0]


def test_reset_request_never_reveals_whether_the_account_exists(client: TestClient, sent: list):
    known = client.post("/api/staff/auth/password-reset/request", json={"email": _make_user(client)}, headers=CSRF)
    unknown = client.post("/api/staff/auth/password-reset/request", json={"email": "ghost@example.com"}, headers=CSRF)
    assert known.status_code == unknown.status_code == 202
    assert known.json() == unknown.json()
    assert len(sent) == 1


def test_reset_flow_sets_new_password_and_token_is_single_use(client: TestClient, sent: list):
    email = _make_user(client)
    _login(client, email)
    session_cookie = client.cookies.get(STAFF_COOKIE_NAME)
    client.post("/api/staff/auth/password-reset/request", json={"email": email}, headers=CSRF)
    message = sent[-1]
    assert message.to == [email] and "30 minutes" in message.body_text
    assert "/dashboard/reset-password?token=" in message.body_text
    token = _token_from(message)

    weak = client.post(
        "/api/staff/auth/password-reset/confirm", json={"token": token, "new_password": "short"}, headers=CSRF
    )
    assert weak.status_code == 422  # a weak password does not burn the token
    ok = client.post(
        "/api/staff/auth/password-reset/confirm",
        json={"token": token, "new_password": "reset-password-3"},
        headers=CSRF,
    )
    assert ok.status_code == 200
    again = client.post(
        "/api/staff/auth/password-reset/confirm",
        json={"token": token, "new_password": "reset-password-4"},
        headers=CSRF,
    )
    assert again.status_code == 400 and again.json()["error"]["code"] == "INVALID_RESET_TOKEN"

    client.cookies.clear()  # one cookie only: the server-set one has a domain, so two would coexist
    client.cookies.set(STAFF_COOKIE_NAME, session_cookie or "")
    assert client.get("/api/staff/auth/me").status_code == 401  # reset ends existing sessions
    assert _login(client, email).status_code == 401
    assert _login(client, email, "reset-password-3").status_code == 200


def test_only_the_latest_reset_link_works(client: TestClient, sent: list):
    email = _make_user(client)
    for _ in range(2):
        client.post("/api/staff/auth/password-reset/request", json={"email": email}, headers=CSRF)
    first, second = _token_from(sent[-2]), _token_from(sent[-1])
    body = {"new_password": "reset-password-5"}
    assert (
        client.post("/api/staff/auth/password-reset/confirm", json={"token": first, **body}, headers=CSRF).status_code
        == 400
    )
    assert (
        client.post("/api/staff/auth/password-reset/confirm", json={"token": second, **body}, headers=CSRF).status_code
        == 200
    )


def test_expired_reset_token_is_refused(client: TestClient):
    email = _make_user(client)
    raw = "expired-token-" + uuid.uuid4().hex

    async def plant() -> None:
        engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
        async with async_sessionmaker(engine, class_=AsyncSession)() as db:
            user = await staff_repository.get_staff_user_by_email(db, email)
            assert user is not None
            past = datetime.now(UTC) - timedelta(minutes=31)
            await staff_repository.create_reset_token(
                db, user.id, staff_auth_service._hash_token(raw), past + timedelta(minutes=30), past
            )
        await engine.dispose()

    assert client.portal is not None
    client.portal.call(plant)
    response = client.post(
        "/api/staff/auth/password-reset/confirm", json={"token": raw, "new_password": "reset-password-6"}, headers=CSRF
    )
    assert response.status_code == 400


def test_reset_requests_are_limited_per_email(client: TestClient, sent: list):
    email = _make_user(client)
    for _ in range(5):
        assert (
            client.post("/api/staff/auth/password-reset/request", json={"email": email}, headers=CSRF).status_code
            == 202
        )
    assert len(sent) == staff_auth_service.MAX_RESET_REQUESTS_PER_HOUR
