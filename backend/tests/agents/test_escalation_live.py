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
from backend.guardrails.runner import continue_turn, run_turn
from backend.guardrails.tools import get_settings
from backend.tests.conftest import all_providers_quota_limited

CASES = {
    "en": "I want to talk to a human. My parcel arrived damaged. My email is {email}, name Ada.",
    "ur": "مجھے کسی انسان سے بات کرنی ہے۔ میرا پارسل ٹوٹا ہوا آیا۔ میری ای میل {email} ہے۔",
    "ur-Latn": "Mujhe insaan se baat karni hai. Mera parcel toota hua aaya. Meri email {email} hai.",
    "ar": "أريد التحدث مع إنسان. وصل طردي تالفاً. بريدي الإلكتروني {email}",
}

# The confirmation reply, in the customer's language (a real customer
# doesn't switch to English, and the agent follows the latest message).
CONFIRM = {
    "en": "Yes, that's correct. Please create the ticket.",
    "ur": "جی ہاں، یہ درست ہے۔ براہ کرم ٹکٹ بنا دیں۔",
    "ur-Latn": "Ji haan, yeh sahi hai. Please ticket bana dein.",
    "ar": "نعم، هذا صحيح. يرجى إنشاء التذكرة.",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("language", list(CASES))
async def test_escalation_creates_ticket_and_quotes_number(language: str, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(get_settings(), "email_check_deliverability", False)
    session_id = f"live-{uuid.uuid4()}"
    # Unique per run: ticket limits allow 3 tickets per email per 24 h (spec 13).
    email = f"ada.test+{uuid.uuid4().hex[:8]}@gmail.com"
    async with AsyncSessionLocal() as db:
        conversation = await repository.get_or_create_conversation(db, session_id)
    context = SupportContext(session_id=session_id, conversation_id=str(conversation.id))
    try:
        outcome = await run_turn(triage_agent, CASES[language].format(email=email), context)
        if outcome.block_reason == "llm_unavailable" and await all_providers_quota_limited():
            pytest.skip("no LLM provider available (external: quota/availability)")
        if context.escalation_ticket_number is None:
            # The agent may confirm the details first; answer once, keeping
            # the first turn's history (as the WebSocket handler does).
            assert outcome.run_result is not None, outcome.output_text
            outcome = await continue_turn(outcome.run_result, CONFIRM[language], context)
            if outcome.block_reason == "llm_unavailable" and await all_providers_quota_limited():
                pytest.skip("no LLM provider available (external: quota/availability)")
        assert context.escalation_ticket_number is not None, outcome.output_text
        assert context.escalation_ticket_number in outcome.output_text
        async with AsyncSessionLocal() as db:
            ticket = await repository.get_open_ticket_for_conversation(db, conversation.id)
        assert ticket is not None and ticket.customer_email == email
    finally:
        await engine.dispose()
