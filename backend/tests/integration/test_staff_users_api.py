"""Chunk 21.5 against real Postgres: admin users CRUD (list, invite with a
72 h set-password link, role/active/name changes, last-admin protection,
deactivation ends access), GET /api/staff/llm/status (no secrets), and the
501 placeholders with their final roles."""

import uuid
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from backend.config import get_settings
from backend.db.models import StaffRole
from backend.notifications.email import OutgoingEmail
from backend.services import staff_auth_service
from backend.tests.integration.staff_world import CSRF, World


@pytest.fixture
def outbox(monkeypatch: pytest.MonkeyPatch) -> list[OutgoingEmail]:
    sent: list[OutgoingEmail] = []

    async def capture(email: OutgoingEmail, label: str) -> None:
        sent.append(email)

    monkeypatch.setattr(staff_auth_service, "send_staff_email", capture)
    monkeypatch.setattr(get_settings(), "dashboard_url", "https://dash.example.com")
    return sent


def _users(world: World) -> list[dict[str, Any]]:
    response = world.client.get("/api/staff/users")
    assert response.status_code == 200, response.text
    return response.json()


def test_agent_gets_403_on_every_users_route(world: World):
    world.login_as(world.staff(StaffRole.AGENT))
    assert world.client.get("/api/staff/users").status_code == 403
    assert world.client.post("/api/staff/users", json={"email": "x@example.com"}, headers=CSRF).status_code == 403
    assert world.client.patch(f"/api/staff/users/{uuid.uuid4()}", json={"name": "x"}, headers=CSRF).status_code == 403


def test_invite_creates_inactive_password_and_emails_a_set_password_link(world: World, outbox: list):
    world.login_as(world.staff(StaffRole.ADMIN))
    email = f"new-{world.tag}@example.com"
    created = world.client.post(
        "/api/staff/users", json={"email": email, "name": "Nadia", "role": "agent"}, headers=CSRF
    )
    assert created.status_code == 201
    body = created.json()
    assert body["email"] == email and body["role"] == "agent" and body["is_active"] is True
    assert "password" not in created.text
    assert email in [u["email"] for u in _users(world)]

    invite = outbox[-1]
    assert invite.to == [email] and "72 hours" in invite.body_text and "agent" in invite.body_text
    link = next(w for w in invite.body_text.split() if w.startswith("https://dash.example.com/"))
    token = parse_qs(urlsplit(link).query)["token"][0]

    # The invite link is a reset token: it sets the password, then login works.
    world.client.cookies.clear()
    confirm = world.client.post(
        "/api/staff/auth/password-reset/confirm", json={"token": token, "new_password": "nadia-pass-123"}, headers=CSRF
    )
    assert confirm.status_code == 200
    login = world.client.post(
        "/api/staff/auth/login", json={"email": email, "password": "nadia-pass-123"}, headers=CSRF
    )
    assert login.status_code == 200 and login.json()["role"] == "agent"


def test_inviting_an_existing_email_is_409(world: World, outbox: list):
    world.login_as(world.staff(StaffRole.ADMIN))
    email = f"dup-{world.tag}@example.com"
    assert world.client.post("/api/staff/users", json={"email": email}, headers=CSRF).status_code == 201
    again = world.client.post("/api/staff/users", json={"email": email.upper()}, headers=CSRF)
    assert again.status_code == 409 and again.json()["error"]["code"] == "STAFF_USER_EXISTS"


def test_change_role_name_and_deactivate_ends_access(world: World):
    admin = world.staff(StaffRole.ADMIN)
    agent = world.staff(StaffRole.AGENT)
    world.login_as(admin)
    promoted = world.client.patch(f"/api/staff/users/{agent[0]}", json={"role": "admin", "name": "Lead"}, headers=CSRF)
    assert promoted.status_code == 200 and promoted.json()["role"] == "admin" and promoted.json()["name"] == "Lead"
    deactivated = world.client.patch(f"/api/staff/users/{agent[0]}", json={"is_active": False}, headers=CSRF)
    assert deactivated.json()["is_active"] is False

    world.client.cookies.clear()
    world.login_as(agent)  # still a validly signed token for that user
    assert world.client.get("/api/staff/auth/me").status_code == 401


def test_last_active_admin_cannot_be_demoted_or_deactivated(world: World, monkeypatch: pytest.MonkeyPatch):
    admin = world.staff(StaffRole.ADMIN)
    world.login_as(admin)

    async def only_one(_db: Any) -> int:
        return 1  # other tests' admins share this database; pretend this is the only one

    from backend.db import staff_repository

    monkeypatch.setattr(staff_repository, "count_active_admins", only_one)
    for change in ({"role": "agent"}, {"is_active": False}):
        response = world.client.patch(f"/api/staff/users/{admin[0]}", json=change, headers=CSRF)
        assert response.status_code == 409 and response.json()["error"]["code"] == "LAST_ADMIN"
    assert world.client.patch(f"/api/staff/users/{admin[0]}", json={"name": "Owner"}, headers=CSRF).status_code == 200


def test_unknown_user_and_unknown_fields(world: World):
    world.login_as(world.staff(StaffRole.ADMIN))
    assert world.client.patch(f"/api/staff/users/{uuid.uuid4()}", json={"name": "x"}, headers=CSRF).status_code == 404
    bad = world.client.patch(f"/api/staff/users/{uuid.uuid4()}", json={"password_hash": "x"}, headers=CSRF)
    assert bad.status_code == 422


# --- llm status -------------------------------------------------------------------------


def test_llm_status_lists_the_chain_without_secrets(world: World, monkeypatch: pytest.MonkeyPatch):
    from backend.llm.provider_config import ProviderConfig
    from backend.model_provider import chat_model

    chain = (
        ProviderConfig(
            index=1,
            name="gemini-paid",
            base_url="https://secret-host.example",
            api_key="sk-SECRET-1",
            model="gemini-flash-latest",
            tier="paid",
        ),
        ProviderConfig(
            index=2,
            name="groq",
            base_url="https://api.groq.com/openai/v1",
            api_key="gsk_SECRET_2",
            model="openai/gpt-oss-120b",
            tier="free",
        ),
    )
    monkeypatch.setattr(type(chat_model), "providers", property(lambda _self: chain))
    world.login_as(world.staff(StaffRole.AGENT))
    response = world.client.get("/api/staff/llm/status")
    assert response.status_code == 200
    providers = response.json()["providers"]
    assert [(p["position"], p["name"], p["model"], p["tier"]) for p in providers] == [
        (1, "gemini-paid", "gemini-flash-latest", "paid"),
        (2, "groq", "openai/gpt-oss-120b", "free"),
    ]
    assert all(p["state"] in {"ok", "cooling", "open"} and p["requests_today"] >= 0 for p in providers)
    assert "SECRET" not in response.text and "secret-host" not in response.text and "api_key" not in response.text


def test_llm_status_requires_staff(world: World):
    assert world.client.get("/api/staff/llm/status").status_code == 401


# --- placeholders -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "method,path,admin_only",
    [
        ("GET", "/api/staff/knowledge-base/documents", True),
        ("POST", "/api/staff/knowledge-base/sync", True),
        ("DELETE", "/api/staff/knowledge-base/documents/abc", True),
        ("GET", "/api/staff/analytics/summary", False),
        ("GET", "/api/staff/analytics/usage", True),
        ("GET", "/api/staff/widget-settings", True),
        ("PUT", "/api/staff/widget-settings", True),
    ],
)
def test_pending_routes_enforce_roles_then_answer_501(world: World, method: str, path: str, admin_only: bool):
    assert world.client.request(method, path, headers=CSRF).status_code == 401
    world.login_as(world.staff(StaffRole.AGENT))
    as_agent = world.client.request(method, path, headers=CSRF)
    assert as_agent.status_code == (403 if admin_only else 501)
    world.client.cookies.clear()
    world.login_as(world.staff(StaffRole.ADMIN))
    as_admin = world.client.request(method, path, headers=CSRF)
    assert as_admin.status_code == 501 and as_admin.json()["error"]["code"] == "NOT_IMPLEMENTED"
