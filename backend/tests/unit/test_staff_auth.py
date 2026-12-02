"""Chunk 21.1 (spec 4, 4.2, 18.5): argon2id hashing, staff JWT session
tokens (expiry, signature, tenant), cookie flags, and the require_staff /
require_admin dependencies including the CSRF header on mutations."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient

from backend.api.errors import register_error_handlers
from backend.auth import staff_auth
from backend.auth.staff_auth import (
    AdminDep,
    InvalidStaffToken,
    StaffDep,
    WeakPasswordError,
    create_session_token,
    decode_session_token,
    hash_password,
    password_needs_rehash,
    set_session_cookie,
    verify_password,
)
from backend.config import get_settings
from backend.db import staff_repository
from backend.db.connection import get_db
from backend.db.models import StaffRole, StaffUser

SECRET = "k" * 40


@pytest.fixture(autouse=True)
def staff_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "staff_jwt_secret", SECRET)


# --- passwords ----------------------------------------------------------------


def test_password_hash_is_argon2id_and_verifies():
    hashed = hash_password("correct horse battery")
    assert hashed.startswith("$argon2id$")
    assert "correct horse" not in hashed
    assert verify_password(hashed, "correct horse battery")
    assert not verify_password(hashed, "correct horse batterx")
    assert not password_needs_rehash(hashed)


def test_same_password_hashes_differently_each_time():
    assert hash_password("0123456789") != hash_password("0123456789")


@pytest.mark.parametrize("password", ["", "short", "123456789"])
def test_passwords_under_ten_characters_are_rejected(password: str):
    with pytest.raises(WeakPasswordError, match="at least 10"):
        hash_password(password)


def test_overlong_passwords_are_rejected_and_never_verify():
    with pytest.raises(WeakPasswordError, match="at most"):
        hash_password("x" * 257)
    assert not verify_password(hash_password("x" * 20), "x" * 10_000)


def test_garbage_hash_never_verifies_and_needs_rehash():
    assert not verify_password("not-a-hash", "whatever123")
    assert password_needs_rehash("not-a-hash")


# --- session tokens -------------------------------------------------------------


def test_session_token_round_trip_uses_configured_ttl(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(get_settings(), "staff_session_ttl_hours", 12)
    user_id = uuid.uuid4()
    now = datetime.now(UTC)
    token, expires_at = create_session_token(user_id, "h", now=now)
    assert timedelta(hours=11, minutes=59) < expires_at - now <= timedelta(hours=12)
    claims = decode_session_token(token)
    assert claims.user_id == user_id


def test_expired_session_token_is_rejected():
    token, _ = create_session_token(uuid.uuid4(), "h", now=datetime.now(UTC) - timedelta(hours=13))
    with pytest.raises(InvalidStaffToken):
        decode_session_token(token)


def test_token_signed_with_another_secret_is_rejected(monkeypatch: pytest.MonkeyPatch):
    token, _ = create_session_token(uuid.uuid4(), "h")
    monkeypatch.setattr(get_settings(), "staff_jwt_secret", "z" * 40)
    with pytest.raises(InvalidStaffToken):
        decode_session_token(token)


def test_tampered_token_is_rejected():
    token, _ = create_session_token(uuid.uuid4(), "h")
    header, payload, signature = token.split(".")
    with pytest.raises(InvalidStaffToken):
        decode_session_token(f"{header}.{payload}x.{signature}")


@pytest.mark.parametrize(
    "overrides",
    [{"tid": "other-tenant"}, {"typ": "customer"}, {"sub": "not-a-uuid"}, {"alg_none": True}],
    ids=["other-tenant", "wrong-type", "bad-subject", "alg-none"],
)
def test_tokens_with_wrong_claims_are_rejected(overrides: dict[str, Any]):
    now = int(datetime.now(UTC).timestamp())
    claims = {
        "sub": str(uuid.uuid4()),
        "tid": get_settings().tenant_id,
        "typ": "staff",
        "sv": "x",
        "iat": now,
        "exp": now + 60,
    }
    if overrides.pop("alg_none", False):
        token = jwt.encode(claims, "", algorithm="none")
    else:
        claims.update(overrides)
        token = jwt.encode(claims, SECRET, algorithm="HS256")
    with pytest.raises(InvalidStaffToken):
        decode_session_token(token)


def test_token_missing_expiry_is_rejected():
    claims = {"sub": str(uuid.uuid4()), "tid": get_settings().tenant_id, "typ": "staff", "iat": 1}
    with pytest.raises(InvalidStaffToken):
        decode_session_token(jwt.encode(claims, SECRET, algorithm="HS256"))


def test_development_without_secret_uses_a_random_process_secret(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(get_settings(), "staff_jwt_secret", "")
    token, _ = create_session_token(uuid.uuid4(), "h")
    decode_session_token(token)  # same process: valid
    with pytest.raises(jwt.PyJWTError):  # not signed with a guessable key
        jwt.decode(token, "secret", algorithms=["HS256"])
    assert staff_auth._dev_secret() != ""


def test_production_without_secret_refuses_to_sign(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(get_settings(), "staff_jwt_secret", "")
    monkeypatch.setattr(get_settings(), "environment", "production")
    with pytest.raises(RuntimeError, match="STAFF_JWT_SECRET"):
        create_session_token(uuid.uuid4(), "h")


# --- cookie -----------------------------------------------------------------------


@pytest.mark.parametrize("environment,secure", [("development", False), ("production", True)])
def test_session_cookie_flags(monkeypatch: pytest.MonkeyPatch, environment: str, secure: bool):
    monkeypatch.setattr(get_settings(), "environment", environment)
    response = Response()
    token, expires_at = create_session_token(uuid.uuid4(), "h")
    set_session_cookie(response, token, expires_at)
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(f"{staff_auth.STAFF_COOKIE_NAME}=")
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie
    assert "Path=/" in cookie
    assert ("Secure" in cookie) is secure
    assert "Max-Age=" in cookie


# --- dependencies -------------------------------------------------------------------


def _user(role: StaffRole = StaffRole.AGENT, *, active: bool = True) -> StaffUser:
    return StaffUser(
        id=uuid.uuid4(),
        tenant_id=get_settings().tenant_id,
        email="agent@example.com",
        name="Agent",
        password_hash="$argon2id$secret-hash",
        role=role,
        is_active=active,
    )


@pytest.fixture
def users(monkeypatch: pytest.MonkeyPatch) -> dict[uuid.UUID, StaffUser]:
    store: dict[uuid.UUID, StaffUser] = {}

    async def fake_get(_db: Any, staff_user_id: uuid.UUID) -> StaffUser | None:
        return store.get(staff_user_id)

    monkeypatch.setattr(staff_repository, "get_staff_user_by_id", fake_get)
    return store


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    register_error_handlers(app)

    async def no_db():
        yield None

    app.dependency_overrides[get_db] = no_db

    @app.get("/staff")
    async def staff_route(staff: StaffDep) -> dict[str, str]:
        return {"id": str(staff.id), "role": staff.role.value}

    @app.post("/staff")
    async def staff_mutation(staff: StaffDep) -> dict[str, str]:
        return {"ok": "yes"}

    @app.get("/admin")
    async def admin_route(staff: AdminDep) -> dict[str, str]:
        return {"ok": "yes"}

    return TestClient(app)


def _login(client: TestClient, user: StaffUser) -> None:
    token, _ = create_session_token(user.id, user.password_hash)
    client.cookies.set(staff_auth.STAFF_COOKIE_NAME, token)


def test_no_cookie_is_401_with_standard_error_body(client: TestClient, users: dict):
    response = client.get("/staff")
    assert response.status_code == 401
    assert response.json() == {"error": {"code": "UNAUTHORIZED", "message": "Please sign in."}}


def test_invalid_cookie_is_401(client: TestClient, users: dict):
    client.cookies.set(staff_auth.STAFF_COOKIE_NAME, "not-a-jwt")
    assert client.get("/staff").status_code == 401


def test_unknown_user_is_401(client: TestClient, users: dict):
    _login(client, _user())  # not in the store
    assert client.get("/staff").status_code == 401


def test_deactivated_user_is_401_even_with_a_valid_token(client: TestClient, users: dict):
    user = _user(active=False)
    users[user.id] = user
    _login(client, user)
    assert client.get("/staff").status_code == 401


def test_agent_can_use_staff_routes_and_role_comes_from_the_database(client: TestClient, users: dict):
    user = _user(StaffRole.AGENT)
    users[user.id] = user
    _login(client, user)
    response = client.get("/staff")
    assert response.status_code == 200
    assert response.json() == {"id": str(user.id), "role": "agent"}
    assert "password_hash" not in response.text and "argon2" not in response.text


def test_agent_gets_403_on_admin_routes(client: TestClient, users: dict):
    user = _user(StaffRole.AGENT)
    users[user.id] = user
    _login(client, user)
    response = client.get("/admin")
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN"


def test_role_change_takes_effect_without_a_new_token(client: TestClient, users: dict):
    user = _user(StaffRole.ADMIN)
    users[user.id] = user
    _login(client, user)
    assert client.get("/admin").status_code == 200
    user.role = StaffRole.AGENT
    assert client.get("/admin").status_code == 403


def test_mutation_without_csrf_header_is_403(client: TestClient, users: dict):
    user = _user()
    users[user.id] = user
    _login(client, user)
    response = client.post("/staff")
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "CSRF_HEADER_MISSING"
    assert client.post("/staff", headers={"X-Requested-With": "something-else"}).status_code == 403


def test_mutation_with_csrf_header_succeeds(client: TestClient, users: dict):
    user = _user()
    users[user.id] = user
    _login(client, user)
    assert client.post("/staff", headers={"X-Requested-With": "dashboard"}).status_code == 200


def test_unauthenticated_mutation_is_401_not_403(client: TestClient, users: dict):
    assert client.post("/staff").status_code == 401


def test_password_change_ends_existing_sessions(client: TestClient, users: dict):
    user = _user()
    users[user.id] = user
    _login(client, user)
    assert client.get("/staff").status_code == 200
    user.password_hash = "$argon2id$new-hash"
    assert client.get("/staff").status_code == 401
