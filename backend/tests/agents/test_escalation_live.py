"""Chunk 20.4 live check (needs a working LLM provider): the Escalation flow
creates a ticket in en, ur, ur-Latn and ar and replies with the ticket
number in the customer's language. Skipped as external when no provider can
answer (quota/availability)."""

import uuid

import pytest

from backend.agents.triage import triage_agent
from backend.db import repository
from backend.db.connection import AsyncSessionLocal, engine
from backend.guardrails.context import SupportContext
from backend.guardrails.runner import run_turn
from backend.guardrails.tools import get_settings

CASES = {
    "en": "I want to talk to a human. My parcel arrived damaged. My email is ada.test@gmail.com, name Ada.",
    "ur": "مجھے کسی انسان سے بات کرنی ہے۔ میرا پارسل ٹوٹا ہوا آیا۔ میری ای میل ada.test@gmail.com ہے۔",
    "ur-Latn": "Mujhe insaan se baat karni hai. Mera parcel toota hua aaya. Meri email ada.test@gmail.com hai.",
    "ar": "أريد التحدث مع إنسان. وصل طردي تالفاً. بريدي الإلكتروني ada.test@gmail.com",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("language", list(CASES))
async def test_escalation_creates_ticket_and_quotes_number(language: str, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(get_settings(), "email_check_deliverability", False)
    session_id = f"live-{uuid.uuid4()}"
    async with AsyncSessionLocal() as db:
        conversation = await repository.get_or_create_conversation(db, session_id)
    context = SupportContext(session_id=session_id, conversation_id=str(conversation.id))
    try:
        outcome = await run_turn(triage_agent, CASES[language], context)
        if outcome.block_reason == "llm_unavailable":
            pytest.skip("no LLM provider available (external: quota/availability)")
        if context.escalation_ticket_number is None:
            # The agent may confirm the issue first; answer once.
            outcome = await run_turn(
                outcome.final_agent, "Yes, that's correct. Please create the ticket.", context, history=None
            )
            if outcome.block_reason == "llm_unavailable":
                pytest.skip("no LLM provider available (external: quota/availability)")
        assert context.escalation_ticket_number is not None, outcome.output_text
        assert context.escalation_ticket_number in outcome.output_text
        async with AsyncSessionLocal() as db:
            ticket = await repository.get_open_ticket_for_conversation(db, conversation.id)
        assert ticket is not None and ticket.customer_email == "ada.test@gmail.com"
    finally:
        await engine.dispose()
