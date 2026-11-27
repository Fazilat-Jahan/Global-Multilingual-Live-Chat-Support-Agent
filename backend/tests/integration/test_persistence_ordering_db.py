"""Spec 12.1 regression against real Postgres (chunk 19.4): on a
fast-failing turn, both the user and the assistant rows are committed
before the terminal event is yielded, and response_completed carries the
assistant row's id. The LLM is replaced by a fake that fails instantly."""

import uuid
from unittest.mock import patch

import pytest

from backend.agents.triage import triage_agent
from backend.db import repository
from backend.db.connection import AsyncSessionLocal, engine
from backend.guardrails.runner import StreamEvent, TurnOutcome
from backend.guardrails.security import SAFE_ERROR_MESSAGE
from backend.services import conversation_service


async def _fast_failing_turn(agent, message, context, history=None):
    yield StreamEvent("agent_started", {"agent": agent.name})
    yield StreamEvent("response_delta", {"delta": SAFE_ERROR_MESSAGE, "agent": agent.name})
    yield StreamEvent("response_completed", {"agent": agent.name, "text": SAFE_ERROR_MESSAGE})
    yield StreamEvent(
        "outcome", {"outcome": TurnOutcome(triage_agent, SAFE_ERROR_MESSAGE, True, "internal_error", None)}
    )


async def _rows(session_id: str) -> list:
    async with AsyncSessionLocal() as db:
        conversation = await repository.get_or_create_conversation(db, session_id)
        return await repository.get_messages(db, conversation.id)


@pytest.fixture(autouse=True)
async def _dispose_engine_after():
    """G4: pooled connections opened on this test's loop must not leak into
    later TestClient-based tests, which run the app on a different loop."""
    yield
    await engine.dispose()


@pytest.mark.asyncio
async def test_fast_failing_turn_commits_both_rows_before_terminal_event():
    session_id = str(uuid.uuid4())
    user_message_id = await conversation_service.persist_user_message(session_id, "hello, my email is a@b.co")

    rows_at_terminal: list | None = None
    completed: StreamEvent | None = None
    with patch.object(conversation_service, "stream_turn", _fast_failing_turn):
        async for event in conversation_service.stream_message(session_id, "hello", user_message_id=user_message_id):
            if event.kind == "response_completed":
                completed = event
                rows_at_terminal = await _rows(session_id)

    assert completed is not None and rows_at_terminal is not None
    roles = [m.role for m in rows_at_terminal]
    assert roles == ["user", "assistant"]
    user_row, assistant_row = rows_at_terminal
    assert str(user_row.id) == user_message_id
    assert "a@b.co" not in user_row.content
    assert completed.payload["message_id"] == str(assistant_row.id)
    assert assistant_row.content == SAFE_ERROR_MESSAGE


@pytest.mark.asyncio
async def test_queued_message_history_excludes_itself_but_sees_prior_reply():
    session_id = str(uuid.uuid4())
    first = await conversation_service.persist_user_message(session_id, "first")
    second = await conversation_service.persist_user_message(session_id, "second (queued)")

    with patch.object(conversation_service, "stream_turn", _fast_failing_turn):
        async for _ in conversation_service.stream_message(session_id, "first", user_message_id=first):
            pass

    session = await conversation_service.load_or_create(session_id, current_user_message_id=second)
    assert session.input_history == [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": SAFE_ERROR_MESSAGE},
    ]


@pytest.mark.asyncio
async def test_persist_error_reply_commits_a_row():
    session_id = str(uuid.uuid4())
    message_id = await conversation_service.persist_error_reply(session_id, SAFE_ERROR_MESSAGE)
    rows = await _rows(session_id)
    assert message_id == str(rows[-1].id)
    assert rows[-1].role == "assistant"
