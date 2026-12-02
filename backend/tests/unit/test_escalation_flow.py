"""Chunk 20.4: Escalation Agent instructions (spec 7.3), escalation triggers
(7.1, 7.2), the WS `escalation` event with ticket_number (spec 12), and
escalated conversations staying ESCALATED."""

from collections.abc import AsyncIterator
from unittest.mock import patch

import pytest
from agents import Agent, RawResponsesStreamEvent

from backend.agents import escalation
from backend.agents.escalation import escalation_agent
from backend.agents.rag import rag_agent
from backend.agents.triage import triage_agent
from backend.guardrails.context import SupportContext
from backend.guardrails.runner import stream_turn


def _text(agent: Agent) -> str:
    return " ".join(str(agent.instructions).split())


@pytest.mark.parametrize(
    "result",
    [
        "TICKET_CREATED",
        "TICKET_INVALID_EMAIL",
        "TICKET_MISSING_ISSUE",
        "TICKET_ALREADY_EXISTS",
        "TICKET_RATE_LIMITED",
        "TICKET_ERROR",
    ],
)
def test_escalation_instructions_handle_every_tool_result(result: str):
    assert f'"{result}' in _text(escalation_agent)


def test_escalation_instructions_cover_the_spec_flow():
    text = _text(escalation_agent)
    for phrase in (
        "email address (required)",
        "description of the issue (required)",
        "name (optional). Ask once; never insist",
        "read it back",
        "Never guess, correct, or change an email address",
        "After 2 invalid attempts",
        "the chat stays open",
        "We've sent a confirmation to",
        "IN ENGLISH",
        '"ur-Latn" for Roman Urdu',
    ):
        assert phrase in text, phrase
    assert "never imply otherwise" in text  # no live human in the chat


def test_fallback_contact_uses_support_reply_to(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(escalation.get_settings(), "support_reply_to", "help@acme.example")
    assert escalation._fallback_contact() == "by email at help@acme.example"
    monkeypatch.setattr(escalation.get_settings(), "support_reply_to", "")
    assert "website" in escalation._fallback_contact()


def test_no_customer_facing_agent_mentions_whatsapp():
    for agent in (triage_agent, rag_agent, escalation_agent):
        assert "whatsapp" not in _text(agent).lower(), agent.name


def test_triage_and_rag_escalation_triggers():
    triage = _text(triage_agent)
    for trigger in ("talk to a human", "complaint", "legal or safety", "damaged or wrong item", "payment dispute"):
        assert trigger in triage, trigger
    rag = _text(rag_agent)
    assert "Hand off to the Escalation Agent straight away" in rag
    assert "offer to connect them with the support team by email" in rag


class _FakeDelta:
    def __init__(self, delta: str) -> None:
        self.type = "response.output_text.delta"
        self.delta = delta


class _FakeResult:
    def __init__(self, text: str, last_agent: Agent, context: SupportContext, ticket: str | None) -> None:
        self.final_output = text
        self.last_agent = last_agent
        self._context = context
        self._ticket = ticket

    async def stream_events(self) -> AsyncIterator:
        if self._ticket:
            self._context.escalation_ticket_number = self._ticket  # what create_support_ticket does
        yield RawResponsesStreamEvent(data=_FakeDelta("Done."))


async def _events(ticket: str | None, last_agent: Agent) -> list:
    context = SupportContext(session_id="s")
    result = _FakeResult("Your request has been forwarded (ticket T-000142).", last_agent, context, ticket)
    with patch("backend.guardrails.runner.Runner.run_streamed", return_value=result):
        return [e async for e in stream_turn(triage_agent, "I want a human", context)]


@pytest.mark.asyncio
async def test_escalation_event_carries_ticket_number():
    events = await _events("T-000142", escalation_agent)
    escalation_events = [e for e in events if e.kind == "escalation"]
    assert [e.payload for e in escalation_events] == [
        {"agent": "Escalation Agent", "ticket_number": "T-000142", "email": None}
    ]
    kinds = [e.kind for e in events]
    assert kinds.index("response_completed") < kinds.index("escalation")


@pytest.mark.asyncio
async def test_no_escalation_event_while_still_collecting_the_email():
    events = await _events(None, escalation_agent)
    assert not [e for e in events if e.kind == "escalation"]


def test_optional_name_never_blocks_ticket_creation():
    """Live finding (Groq gpt-oss-120b, Roman Urdu): the agent asked for the
    optional name again after the customer said to create the ticket."""
    raw = escalation_agent.instructions
    assert isinstance(raw, str)
    text = " ".join(raw.split())
    assert "Ask for it at most once" in text
    assert "tells you to go ahead, create the ticket without it" in text
    assert "call create_support_ticket in that same turn; do not ask anything else first" in text
