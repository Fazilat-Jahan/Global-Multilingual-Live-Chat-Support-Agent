"""Chunk 20.7 against real Postgres + Redis: the fallback form creates a
ticket on the session's conversation with the fixed staff summary."""

import uuid

import pytest

from backend.db import repository
from backend.db.connection import AsyncSessionLocal, engine
from backend.db.models import ConversationStatus
from backend.guardrails import tools as guardrail_tools
from backend.services import ticket_service
from backend.services.ticket_service import FALLBACK_FORM_SUMMARY, TicketOutcome


@pytest.fixture(autouse=True)
async def _dispose_engine_after(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(guardrail_tools.get_settings(), "email_check_deliverability", False)
    yield
    await engine.dispose()


@pytest.mark.asyncio
async def test_fallback_form_creates_ticket_on_session_conversation():
    session_id = f"fb-{uuid.uuid4()}"
    result = await ticket_service.create_from_fallback_form(
        session_id=session_id,
        email=f"{uuid.uuid4().hex[:8]}@example.com",
        issue="<b>Mera</b> order nahin aaya",
        language="ur_Latn",
        client_ip=f"198.18.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}",
    )
    assert result.outcome == TicketOutcome.CREATED and result.ticket is not None
    ticket = result.ticket
    assert ticket.summary == FALLBACK_FORM_SUMMARY
    assert ticket.reason == "fallback_form"
    assert (ticket.customer_language, ticket.issue_description) == ("ur-Latn", "Mera order nahin aaya")
    async with AsyncSessionLocal() as db:
        conversation = await repository.get_conversation_by_session_id(db, session_id)
    assert conversation is not None and ticket.conversation_id == conversation.id
    assert conversation.status == ConversationStatus.ESCALATED
