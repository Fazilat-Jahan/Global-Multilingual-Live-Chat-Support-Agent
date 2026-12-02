"""Spec 12.1 persistence ordering (chunk 19.4), without Postgres:

- the assistant reply is committed before response_completed / escalation
  are yielded, and those events carry the persisted message_id;
- the WebSocket handler commits the user message before message_received,
  and refuses to acknowledge a message it could not persist.
"""

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from starlette.testclient import TestClient

from backend.agents.escalation import escalation_agent
from backend.agents.triage import triage_agent
from backend.db.models import Conversation, Message
from backend.guardrails.runner import StreamEvent, TurnOutcome
from backend.guardrails.security import SAFE_ERROR_MESSAGE
from backend.main import app
from backend.services import conversation_service
from backend.websocket.message_queue import remove_queue

ASSISTANT_MESSAGE_ID = "11111111-1111-1111-1111-111111111111"


def _fake_session() -> conversation_service.ConversationSession:
    conversation = Conversation(id=uuid.uuid4(), session_id="s-1", tenant_id="default")
    return conversation_service.ConversationSession(
        conversation=conversation, resume_agent=triage_agent, input_history=[]
    )


async def _collect(stream) -> list[StreamEvent]:
    return [event async for event in stream]


def _patched_turn(events: list[StreamEvent], log: list[str]):
    async def fake_stream_turn(*_args, **_kwargs):
        for event in events:
            log.append(f"runner:{event.kind}")
            yield event

    async def fake_record(*_args, **_kwargs) -> str:
        log.append("persist:assistant")
        return ASSISTANT_MESSAGE_ID

    return (
        patch.object(conversation_service, "persist_user_message", AsyncMock(return_value="user-msg-id")),
        patch.object(conversation_service, "load_or_create", AsyncMock(return_value=_fake_session())),
        patch.object(conversation_service, "stream_turn", fake_stream_turn),
        patch.object(conversation_service, "record_assistant_reply", fake_record),
    )


async def _run_stream(events: list[StreamEvent], log: list[str], **kwargs) -> list[StreamEvent]:
    p1, p2, p3, p4 = _patched_turn(events, log)
    with p1, p2, p3, p4:
        out: list[StreamEvent] = []
        async for event in conversation_service.stream_message("s-1", "hello", **kwargs):
            log.append(f"yield:{event.kind}")
            out.append(event)
    return out


@pytest.mark.asyncio
async def test_fast_failing_turn_persists_assistant_before_response_completed():
    failed = TurnOutcome(triage_agent, SAFE_ERROR_MESSAGE, True, "internal_error", None)
    events = [
        StreamEvent("agent_started", {"agent": triage_agent.name}),
        StreamEvent("response_delta", {"delta": SAFE_ERROR_MESSAGE, "agent": triage_agent.name}),
        StreamEvent("response_completed", {"agent": triage_agent.name, "text": SAFE_ERROR_MESSAGE}),
        StreamEvent("outcome", {"outcome": failed}),
    ]
    log: list[str] = []
    out = await _run_stream(events, log, user_message_id="already-persisted")

    assert log.index("persist:assistant") < log.index("yield:response_completed")
    completed = next(e for e in out if e.kind == "response_completed")
    assert completed.payload["message_id"] == ASSISTANT_MESSAGE_ID
    assert out[-1].kind == "outcome"


@pytest.mark.asyncio
async def test_escalation_event_is_sent_after_persistence_with_message_id():
    outcome = TurnOutcome(escalation_agent, "Ticket created.", False, None, None)
    events = [
        StreamEvent("agent_started", {"agent": triage_agent.name}),
        StreamEvent("response_completed", {"agent": escalation_agent.name, "text": "Ticket created."}),
        StreamEvent("escalation", {"agent": escalation_agent.name}),
        StreamEvent("outcome", {"outcome": outcome}),
    ]
    log: list[str] = []
    out = await _run_stream(events, log, user_message_id="already-persisted")

    persisted_at = log.index("persist:assistant")
    assert persisted_at < log.index("yield:response_completed") < log.index("yield:escalation")
    escalation = next(e for e in out if e.kind == "escalation")
    assert escalation.payload["message_id"] == ASSISTANT_MESSAGE_ID


@pytest.mark.asyncio
async def test_stream_message_persists_user_message_first_when_not_yet_persisted():
    log: list[str] = []
    outcome = TurnOutcome(triage_agent, "Hi!", False, None, None)
    events = [
        StreamEvent("response_completed", {"agent": triage_agent.name, "text": "Hi!"}),
        StreamEvent("outcome", {"outcome": outcome}),
    ]
    p1, p2, p3, p4 = _patched_turn(events, log)
    with p1 as persist_user, p2 as load, p3, p4:
        await _collect(conversation_service.stream_message("s-1", "hello"))
    persist_user.assert_awaited_once_with("s-1", "hello", None)
    assert load.await_args.kwargs["current_user_message_id"] == "user-msg-id"


def _message(role: str, content: str, at: datetime) -> Message:
    return Message(id=uuid.uuid4(), role=role, content=content, created_at=at)


def test_input_history_excludes_current_and_later_user_messages():
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    earlier = _message("user", "first", t0)
    reply = _message("assistant", "first reply", t0 + timedelta(seconds=1))
    current = _message("user", "second", t0 + timedelta(seconds=2))
    queued = _message("user", "third (still queued)", t0 + timedelta(seconds=3))
    late_reply = _message("assistant", "reply committed after queued arrived", t0 + timedelta(seconds=4))

    history = conversation_service._build_input_history([earlier, reply, current, queued, late_reply], str(current.id))

    assert history == [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "first reply"},
        {"role": "assistant", "content": "reply committed after queued arrived"},
    ]


def test_input_history_without_current_id_keeps_everything():
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    messages = [_message("user", "a", t0), _message("assistant", "b", t0 + timedelta(seconds=1))]
    assert len(conversation_service._build_input_history(messages, None)) == 2


async def _mock_stream(session_id, content, customer_id=None, user_message_id=None, client_ip=None):
    yield StreamEvent(
        "response_completed", {"agent": triage_agent.name, "text": "ok", "message_id": ASSISTANT_MESSAGE_ID}
    )
    yield StreamEvent("outcome", {"outcome": TurnOutcome(triage_agent, "ok", False, None, None)})


@pytest.mark.asyncio
async def test_handler_commits_user_message_before_message_received():
    persist = AsyncMock(return_value="persisted-user-id")
    seen_ids: list[str | None] = []

    async def recording_stream(session_id, content, customer_id=None, user_message_id=None, client_ip=None):
        seen_ids.append(user_message_id)
        async for event in _mock_stream(session_id, content):
            yield event

    with (
        patch("backend.websocket.handler.persist_user_message", persist),
        patch("backend.websocket.handler.stream_message", side_effect=recording_stream),
    ):
        with TestClient(app) as client, client.websocket_connect("/ws/chat") as ws:
            sid = ws.receive_json()["session_id"]
            ws.send_json({"type": "user_message", "message_id": "m1", "content": "hello"})
            received = ws.receive_json()
            assert received == {"type": "message_received", "message_id": "m1"}
            # Committed by the time the acknowledgement is on the wire.
            persist.assert_awaited_once_with(sid, "hello")
            completed = ws.receive_json()
            while completed["type"] != "response_completed":
                completed = ws.receive_json()
            assert completed["message_id"] == ASSISTANT_MESSAGE_ID
    remove_queue(sid)
    # The turn is told which row is the current message (no double insert).
    assert seen_ids == ["persisted-user-id"]


@pytest.mark.asyncio
async def test_handler_does_not_acknowledge_a_message_it_could_not_persist():
    persist = AsyncMock(side_effect=RuntimeError("db down"))
    stream = AsyncMock()
    with (
        patch("backend.websocket.handler.persist_user_message", persist),
        patch("backend.websocket.handler.stream_message", stream),
    ):
        with TestClient(app) as client, client.websocket_connect("/ws/chat") as ws:
            sid = ws.receive_json()["session_id"]
            ws.send_json({"type": "user_message", "message_id": "m1", "content": "hello"})
            event = ws.receive_json()
            assert event["type"] == "error"
            assert event["message"] == SAFE_ERROR_MESSAGE
            assert "db down" not in str(event)
    remove_queue(sid)
    stream.assert_not_called()


@pytest.mark.asyncio
async def test_handler_persists_error_reply_before_terminal_error_event():
    order: list[str] = []

    async def exploding_stream(*_args, **_kwargs):
        raise RuntimeError("boom")
        yield  # pragma: no cover - makes this an async generator

    async def fake_persist_error(session_id: str, text: str) -> str:
        order.append("persist:error")
        return "error-msg-id"

    with (
        patch("backend.websocket.handler.persist_user_message", AsyncMock(return_value="u1")),
        patch("backend.websocket.handler.stream_message", side_effect=exploding_stream),
        patch("backend.websocket.handler.persist_error_reply", side_effect=fake_persist_error),
    ):
        with TestClient(app) as client, client.websocket_connect("/ws/chat") as ws:
            sid = ws.receive_json()["session_id"]
            ws.send_json({"type": "user_message", "message_id": "m1", "content": "hello"})
            assert ws.receive_json()["type"] == "message_received"
            event = ws.receive_json()
            while event["type"] != "error":
                event = ws.receive_json()
            order.append("send:error")
            assert event["message_id"] == "error-msg-id"
            assert "boom" not in str(event)
    remove_queue(sid)
    assert order == ["persist:error", "send:error"]


@pytest.mark.asyncio
async def test_handler_passes_client_ip_to_the_turn():
    seen: list[str | None] = []

    async def recording_stream(session_id, content, customer_id=None, user_message_id=None, client_ip=None):
        seen.append(client_ip)
        async for event in _mock_stream(session_id, content):
            yield event

    with (
        patch("backend.websocket.handler.persist_user_message", AsyncMock(return_value="u1")),
        patch("backend.websocket.handler.stream_message", side_effect=recording_stream),
    ):
        with TestClient(app) as client, client.websocket_connect("/ws/chat") as ws:
            sid = ws.receive_json()["session_id"]
            ws.send_json({"type": "user_message", "message_id": "m1", "content": "hello"})
            event = ws.receive_json()
            while event["type"] != "response_completed":
                event = ws.receive_json()
    remove_queue(sid)
    assert seen == ["testclient"]
