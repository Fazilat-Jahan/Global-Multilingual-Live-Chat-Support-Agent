"""Spec 9.1 row 3 against real Postgres (chunk 19.8): once a conversation
holds 200 messages, the next message is refused (not stored) and the
conversation is auto-closed."""

import uuid

import pytest

from backend.db import repository
from backend.db.connection import AsyncSessionLocal, engine
from backend.db.models import ConversationStatus
from backend.services import conversation_service


@pytest.fixture(autouse=True)
async def _dispose_engine_after():
    """G4: pooled connections opened on this test's loop must not leak into
    later TestClient-based tests, which run the app on a different loop."""
    yield
    await engine.dispose()


@pytest.mark.asyncio
async def test_201st_message_is_refused_and_conversation_closed():
    session_id = str(uuid.uuid4())
    async with AsyncSessionLocal() as db:
        conversation = await repository.get_or_create_conversation(db, session_id)
        conversation_id = conversation.id
        for i in range(conversation_service.MAX_MESSAGES_PER_CONVERSATION):
            await repository.add_message(db, conversation_id, role="user" if i % 2 == 0 else "assistant", content="x")

    with pytest.raises(conversation_service.ConversationLimitReached):
        await conversation_service.persist_user_message(session_id, "one too many")

    async with AsyncSessionLocal() as db:
        assert await repository.count_messages(db, conversation_id) == 200
        closed = await repository.get_conversation_by_id(db, conversation_id)
    assert closed is not None and closed.status == ConversationStatus.CLOSED


@pytest.mark.asyncio
async def test_messages_below_the_limit_are_stored():
    session_id = str(uuid.uuid4())
    message_id = await conversation_service.persist_user_message(session_id, "hello")
    assert message_id
