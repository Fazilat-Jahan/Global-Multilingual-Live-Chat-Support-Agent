"""Chunk 19.8: one automated test per spec 9.1 input-limit row, the
MAX_CONCURRENT_WS cap (close 1013), and no unauthenticated ticket API."""

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend.agents.triage import triage_agent
from backend.db.models import Message
from backend.guardrails.runner import StreamEvent, TurnOutcome
from backend.main import app
from backend.services import conversation_service
from backend.services.conversation_service import CONVERSATION_LIMIT_MESSAGE, ConversationLimitReached
from backend.websocket import handler
from backend.websocket.message_queue import remove_queue


async def _ok_stream(session_id, content, customer_id=None, user_message_id=None, client_ip=None):
    yield StreamEvent("response_completed", {"agent": triage_agent.name, "text": "ok", "message_id": "a1"})
    yield StreamEvent("outcome", {"outcome": TurnOutcome(triage_agent, "ok", False, None, None)})


@pytest.fixture
def persist() -> AsyncMock:
    mock = AsyncMock(side_effect=lambda *_a, **_k: str(uuid.uuid4()))
    with (
        patch("backend.websocket.handler.persist_user_message", mock),
        patch("backend.websocket.handler.stream_message", side_effect=_ok_stream),
    ):
        yield mock


def _send_and_receive(payload: dict | str) -> dict:
    with TestClient(app) as client, client.websocket_connect("/ws/chat") as ws:
        sid = ws.receive_json()["session_id"]
        if isinstance(payload, str):
            ws.send_text(payload)
        else:
            ws.send_json(payload)
        event = ws.receive_json()
    remove_queue(sid)
    return event


# --- Row 1: single message 2,000 characters → friendly error -------------


def test_message_over_2000_chars_gets_friendly_error_and_is_not_stored(persist: AsyncMock) -> None:
    event = _send_and_receive({"type": "user_message", "message_id": "m1", "content": "a" * 2001})
    assert event["type"] == "error"
    assert event["code"] == "MESSAGE_TOO_LONG"
    assert "2000" in event["message"]
    persist.assert_not_awaited()


def test_message_of_exactly_2000_chars_is_accepted(persist: AsyncMock) -> None:
    event = _send_and_receive({"type": "user_message", "message_id": "m1", "content": "a" * 2000})
    assert event == {"type": "message_received", "message_id": "m1"}
    persist.assert_awaited_once()


# --- Row 2: frame payload 8 KB → frame rejected ---------------------------


def test_frame_over_8kb_is_rejected_and_connection_stays_usable(persist: AsyncMock) -> None:
    oversized = '{"type": "user_message", "content": "' + "b" * (8 * 1024) + '"}'
    with TestClient(app) as client, client.websocket_connect("/ws/chat") as ws:
        sid = ws.receive_json()["session_id"]
        ws.send_text(oversized)
        rejected = ws.receive_json()
        ws.send_json({"type": "user_message", "message_id": "m2", "content": "hello"})
        accepted = ws.receive_json()
    remove_queue(sid)
    assert rejected["type"] == "error" and rejected["code"] == "FRAME_TOO_LARGE"
    assert accepted == {"type": "message_received", "message_id": "m2"}
    persist.assert_awaited_once()


# --- Row 3: 200 messages per conversation → auto-close + new conversation --


def test_conversation_limit_reached_tells_customer_to_start_a_new_conversation(persist: AsyncMock) -> None:
    persist.side_effect = ConversationLimitReached
    event = _send_and_receive({"type": "user_message", "message_id": "m1", "content": "hello"})
    assert event["type"] == "error"
    assert event["code"] == "CONVERSATION_LIMIT_REACHED"
    assert event["message"] == CONVERSATION_LIMIT_MESSAGE
    assert "new conversation" in event["message"]


def test_conversation_limit_constant_matches_spec() -> None:
    assert conversation_service.MAX_MESSAGES_PER_CONVERSATION == 200


# --- Row 4: history sent to LLM → 50 most recent (FIFO) --------------------


def test_history_sent_to_llm_is_truncated_to_50_most_recent() -> None:
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    messages = [
        Message(
            id=uuid.uuid4(),
            role="user" if i % 2 == 0 else "assistant",
            content=f"m{i}",
            created_at=t0 + timedelta(seconds=i),
        )
        for i in range(60)
    ]
    history = conversation_service._build_input_history(messages, None)
    assert len(history) == 50
    assert history[0]["content"] == "m10"
    assert history[-1]["content"] == "m59"


# --- Row 5: attachments → rejected with explanation -------------------------


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "user_message", "message_id": "m1", "content": "see file", "attachments": [{"name": "x.png"}]},
        {"type": "user_message", "message_id": "m1", "content": {"type": "image", "data": "..."}},
    ],
    ids=["attachments-field", "non-text-content"],
)
def test_attachments_are_rejected_with_explanation(persist: AsyncMock, payload: dict) -> None:
    event = _send_and_receive(payload)
    assert event["type"] == "error"
    assert event["code"] == "ATTACHMENTS_NOT_SUPPORTED"
    assert "text" in event["message"]
    persist.assert_not_awaited()


# --- MAX_CONCURRENT_WS → close 1013 ----------------------------------------


def test_max_concurrent_ws_closes_extra_connections_with_1013(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(handler.settings, "max_concurrent_ws", 0)
    with TestClient(app) as client, client.websocket_connect("/ws/chat") as ws:
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_json()
    assert exc_info.value.code == 1013


def test_under_max_concurrent_ws_connections_are_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    # Cap relative to whatever this process already holds; per-IP limit off so
    # only MAX_CONCURRENT_WS decides.
    monkeypatch.setattr(handler.settings, "max_concurrent_ws", handler.manager.active_count + 1)
    monkeypatch.setattr(handler.settings, "rate_limit_enabled", False)
    with TestClient(app) as client, client.websocket_connect("/ws/chat") as ws:
        connected = ws.receive_json()
    remove_queue(connected["session_id"])
    assert connected["type"] == "connected"


# --- No unauthenticated ticket API -----------------------------------------


@pytest.mark.parametrize("path", ["/tickets", "/tickets/TKT-1"])
def test_unauthenticated_ticket_routes_are_gone(path: str) -> None:
    with TestClient(app) as client:
        response = client.get(path)
    assert response.status_code == 404
    assert "ticket_id" not in response.text


def test_no_registered_route_exposes_tickets_publicly() -> None:
    paths = [getattr(route, "path", "") for route in app.routes]
    assert not [p for p in paths if "ticket" in p.lower()]
