"""Phase 21 gate (spec 18.2, 18.5; CLAUDE.md §5 rule 14): a role matrix
generated from the app's real route table, so every staff route added later
is covered automatically.

- anonymous -> 401 on every /api/staff route except the auth entry points
- agent -> 403 on every route that depends on require_admin
- every POST/PUT/PATCH/DELETE without `X-Requested-With: dashboard` -> 403
- no response ever contains a password hash or the session token
"""

import uuid
from typing import Any

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from backend.auth import staff_auth
from backend.auth.staff_auth import STAFF_COOKIE_NAME, create_session_token, require_admin
from backend.config import get_settings
from backend.db import staff_repository
from backend.db.connection import get_db
from backend.db.models import StaffRole, StaffUser
from backend.main import app

PUBLIC_AUTH = {
    ("POST", "/api/staff/auth/login"),
    ("POST", "/api/staff/auth/logout"),
    ("POST", "/api/staff/auth/password-reset/request"),
    ("POST", "/api/staff/auth/password-reset/confirm"),
}
MUTATIONS = {"POST", "PUT", "PATCH", "DELETE"}
HASH = "$argon2id$v=19$m=65536,t=3,p=4$c2FsdHNhbHQ$aGFzaGhhc2hoYXNo"


def _depends_on(route: APIRoute, dependency: Any) -> bool:
    stack = list(route.dependant.dependencies)
    while stack:
        dep = stack.pop()
        if dep.call is dependency:
            return True
        stack.extend(dep.dependencies)
    return False


def _api_routes(routes: list[Any]) -> list[APIRoute]:
    """Flattens the route table; FastAPI >= 0.14x wraps each include_router
    in an object exposing `original_router`."""
    found: list[APIRoute] = []
    for route in routes:
        if isinstance(route, APIRoute):
            found.append(route)
        elif hasattr(route, "original_router"):
            found.extend(_api_routes(route.original_router.routes))
    return found


def _staff_routes() -> list[tuple[str, str, bool]]:
    routes = []
    for route in _api_routes(list(app.routes)):
        if route.path.startswith("/api/staff"):
            for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
                routes.append((method, route.path, _depends_on(route, require_admin)))
    return routes


ROUTES = _staff_routes()
IDS = [f"{m} {p}" for m, p, _ in ROUTES]


def _url(path: str) -> str:
    return (
        path.replace("{ticket_id}", str(uuid.uuid4()))
        .replace("{conversation_id}", str(uuid.uuid4()))
        .replace("{user_id}", str(uuid.uuid4()))
        .replace("{document_id}", "doc-1")
    )


class Harness:
    def __init__(self, client: TestClient, users: dict[uuid.UUID, StaffUser]) -> None:
        self.client = client
        self.users = users

    def request(self, method: str, url: str, **kwargs: Any):
        return self.client.request(method, url, **kwargs)


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(get_settings(), "staff_jwt_secret", "m" * 40)
    users: dict[uuid.UUID, StaffUser] = {}

    async def by_id(_db: Any, staff_user_id: uuid.UUID) -> StaffUser | None:
        return users.get(staff_user_id)

    monkeypatch.setattr(staff_repository, "get_staff_user_by_id", by_id)

    async def no_db():
        yield None

    app.dependency_overrides[get_db] = no_db
    try:
        yield Harness(TestClient(app, raise_server_exceptions=False), users)
    finally:
        app.dependency_overrides.pop(get_db, None)


def _login(client: Harness, role: StaffRole) -> str:
    user = StaffUser(
        id=uuid.uuid4(),
        email=f"{role.value}@example.com",
        name=role.value,
        password_hash=HASH,
        role=role,
        is_active=True,
    )
    client.users[user.id] = user
    token, _ = create_session_token(user.id, user.password_hash)
    client.client.cookies.set(STAFF_COOKIE_NAME, token)
    return token


def test_matrix_covers_the_staff_api():
    paths = {path for _, path, _ in ROUTES}
    assert {"/api/staff/tickets", "/api/staff/users", "/api/staff/auth/me", "/api/staff/llm/status"} <= paths
    assert any(admin for _, _, admin in ROUTES) and any(not admin for _, _, admin in ROUTES)


@pytest.mark.parametrize("method,path,admin_only", ROUTES, ids=IDS)
def test_anonymous_gets_401_everywhere_except_auth_entry_points(client, method: str, path: str, admin_only: bool):
    response = client.request(method, _url(path), headers={"X-Requested-With": "dashboard"}, json={})
    if (method, path) in PUBLIC_AUTH:
        assert response.status_code != 401  # no session needed (body validation answers first)
    else:
        assert response.status_code == 401, response.text
        assert response.json()["error"]["code"] == "UNAUTHORIZED"


@pytest.mark.parametrize(
    "method,path,admin_only", [r for r in ROUTES if r[2]], ids=[i for i, r in zip(IDS, ROUTES) if r[2]]
)
def test_agent_gets_403_on_every_admin_route(client, method: str, path: str, admin_only: bool):
    _login(client, StaffRole.AGENT)
    response = client.request(method, _url(path), headers={"X-Requested-With": "dashboard"}, json={})
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "FORBIDDEN"


@pytest.mark.parametrize(
    "method,path,admin_only",
    [r for r in ROUTES if r[0] in MUTATIONS],
    ids=[i for i, r in zip(IDS, ROUTES) if r[0] in MUTATIONS],
)
def test_every_mutation_requires_the_csrf_header(client, method: str, path: str, admin_only: bool):
    _login(client, StaffRole.ADMIN)
    response = client.request(method, _url(path), json={})
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "CSRF_HEADER_MISSING"


@pytest.mark.parametrize("method,path,admin_only", ROUTES, ids=IDS)
def test_no_response_leaks_password_hash_or_session_token(client, method: str, path: str, admin_only: bool):
    token = _login(client, StaffRole.ADMIN)
    response = client.request(method, _url(path), headers={"X-Requested-With": "dashboard"}, json={})
    body = response.text
    assert "password_hash" not in body and "$argon2" not in body and token not in body
    assert staff_auth.STAFF_COOKIE_NAME not in body
