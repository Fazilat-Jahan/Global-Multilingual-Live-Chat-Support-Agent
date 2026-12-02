"""Chunk 20.7: POST /api/widget/fallback-ticket — session token required,
validation, each outcome; and the `degraded` flag that makes the widget show
the form."""

from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.api import widget
from backend.auth.authentication import issue_session_token
from backend.db.models import Ticket, TicketStatus
from backend.guardrails.ticket_input import InvalidEmail, MissingIssue
from backend.main import app
from backend.services import escalation_service, ticket_service
from backend.services.ticket_service import TicketOutcome, TicketResult

BODY = {"session_id": "sess-1", "email": "ada@example.com", "issue": "My order is broken", "language": "ur"}


@pytest.fixture
def secret(monkeypatch: pytest.MonkeyPatch) -> str:
    from backend.auth import authentication

    value = "s" * 40
    monkeypatch.setattr(authentication.settings, "session_secret", value)
    monkeypatch.setattr(widget.get_settings(), "session_secret", value)
    return value


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {
        "result": TicketResult(TicketOutcome.CREATED, Ticket(number=142, status=TicketStatus.OPEN))
    }
    state["calls"] = []
    state["scheduled"] = []

    async def fake(**kwargs: Any) -> TicketResult:
        state["calls"].append(kwargs)
        if isinstance(state["result"], BaseException):
            raise state["result"]
        return state["result"]

    monkeypatch.setattr(ticket_service, "create_from_fallback_form", fake)
    monkeypatch.setattr(escalation_service, "schedule_ticket_notifications", state["scheduled"].append)
    return state


def _post(body: dict, token: str | None = None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    with TestClient(app) as client:
        return client.post("/api/widget/fallback-ticket", json=body, headers=headers)


def test_requires_a_session_token(secret, service):
    response = _post(BODY)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHORIZED"
    assert service["calls"] == []


def test_rejects_a_token_for_another_session(secret, service):
    other_token, _ = issue_session_token("someone-else")
    assert _post(BODY, other_token).status_code == 401
    assert service["calls"] == []


def test_created_with_valid_token(secret, service):
    token, _ = issue_session_token("sess-1")
    response = _post(BODY, token)
    assert response.status_code == 201
    assert response.json() == {"status": "created", "ticket_number": "T-000142"}
    (call,) = service["calls"]
    assert (call["session_id"], call["email"], call["language"]) == ("sess-1", "ada@example.com", "ur")
    assert call["client_ip"] == "testclient"
    assert [t.number for t in service["scheduled"]] == [142]


def test_already_exists(secret, service):
    service["result"] = TicketResult(TicketOutcome.ALREADY_EXISTS, Ticket(number=7))
    token, _ = issue_session_token("sess-1")
    response = _post(BODY, token)
    assert (response.status_code, response.json()["ticket_number"]) == (200, "T-000007")
    assert service["scheduled"] == []


def test_rate_limited_returns_429_with_retry_after(secret, service):
    service["result"] = TicketResult(TicketOutcome.RATE_LIMITED, Ticket(number=3), limit="ip")
    token, _ = issue_session_token("sess-1")
    response = _post(BODY, token)
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "3600"
    error = response.json()["error"]
    assert error["code"] == "TICKET_RATE_LIMITED" and error["ticket_number"] == "T-000003"
    assert "ip" not in error["message"].lower()


@pytest.mark.parametrize(
    "exc,code", [(InvalidEmail("bad"), "TICKET_INVALID_EMAIL"), (MissingIssue("x"), "TICKET_MISSING_ISSUE")]
)
def test_validation_errors(secret, service, exc, code):
    service["result"] = exc
    token, _ = issue_session_token("sess-1")
    response = _post(BODY, token)
    assert response.status_code == 422 and response.json()["error"]["code"] == code


def test_unexpected_failure_is_safe(secret, service):
    service["result"] = RuntimeError("password authentication failed for user postgres")
    token, _ = issue_session_token("sess-1")
    response = _post(BODY, token)
    assert response.status_code == 500
    assert "postgres" not in response.text and response.json()["error"]["code"] == "TICKET_ERROR"


@pytest.mark.parametrize(
    "field,value", [("email", "x" * 255), ("issue", "y" * 2001), ("issue", ""), ("session_id", "")]
)
def test_body_bounds(secret, service, field, value):
    token, _ = issue_session_token("sess-1")
    assert _post({**BODY, field: value}, token).status_code == 422
    assert service["calls"] == []


def test_dev_without_session_secret_is_allowed_like_the_websocket(monkeypatch, service):
    monkeypatch.setattr(widget.get_settings(), "session_secret", "")
    monkeypatch.setattr(widget.get_settings(), "environment", "development")
    assert _post(BODY).status_code == 201


def test_production_without_token_is_refused_even_without_secret(monkeypatch, service):
    monkeypatch.setattr(widget.get_settings(), "session_secret", "")
    monkeypatch.setattr(widget.get_settings(), "environment", "production")
    assert _post(BODY).status_code == 401


@pytest.mark.asyncio
async def test_degraded_reply_is_flagged_for_the_fallback_form():
    from agents import Agent, Model

    from backend.guardrails.context import SupportContext
    from backend.guardrails.runner import stream_turn
    from backend.llm.fallback_model import FallbackChatModel
    from backend.llm.provider_config import ProviderChain

    def no_model(_provider: object) -> Model:
        raise AssertionError("no provider is configured")

    model = FallbackChatModel(chain_loader=lambda: ProviderChain(providers=()), model_factory=no_model)
    agent = Agent(name="Triage Agent", instructions="x", model=model)
    events = [e async for e in stream_turn(agent, "hello there", SupportContext(session_id="s"))]
    completed = next(e for e in events if e.kind == "response_completed")
    assert completed.payload["degraded"] is True
