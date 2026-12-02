"""Direct tests of the create_support_ticket tool guardrail and the
ticket-input normalizers (no LLM/Runner, no DNS)."""

import json

import pytest
from agents.tool_context import ToolContext
from agents.tool_guardrails import ToolInputGuardrailData

from backend.agents.triage import triage_agent
from backend.db.models import TicketPriority
from backend.guardrails import ticket_input
from backend.guardrails import tools as guardrail_tools
from backend.guardrails.context import SupportContext
from backend.guardrails.tools import validate_ticket_input


def _data(args: dict | str) -> ToolInputGuardrailData:
    tool_context = ToolContext(
        context=SupportContext(session_id="test-session"),
        tool_name="create_support_ticket",
        tool_call_id="call_1",
        tool_arguments=args if isinstance(args, str) else json.dumps(args),
    )
    return ToolInputGuardrailData(context=tool_context, agent=triage_agent)


@pytest.fixture(autouse=True)
def no_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guardrail_tools.get_settings(), "email_check_deliverability", False)


@pytest.mark.asyncio
async def test_rejects_unparseable_arguments_as_invalid_email():
    result = await validate_ticket_input.guardrail_function(_data("{not json"))
    assert result.behavior == {"type": "reject_content", "message": "TICKET_INVALID_EMAIL"}


@pytest.mark.asyncio
async def test_rejects_empty_issue_and_summary():
    args = {"customer_email": "a@example.com", "issue_description": " ", "summary_for_staff": "<p></p>"}
    result = await validate_ticket_input.guardrail_function(_data(args))
    assert result.behavior["message"] == "TICKET_MISSING_ISSUE"


@pytest.mark.asyncio
async def test_allows_valid_ticket():
    args = {"customer_email": "a@example.com", "issue_description": "Order damaged", "summary_for_staff": "Damaged"}
    result = await validate_ticket_input.guardrail_function(_data(args))
    assert result.behavior["type"] == "allow"


def test_clean_text_strips_html_and_control_characters_and_bounds_length():
    assert ticket_input.clean_text("<b>Hi</b>\x00 there\u202e!", 100) == "Hi there!"
    assert ticket_input.clean_text("&lt;script&gt;x", 100) == "x"
    assert ticket_input.clean_text("a" * 50, 10) == "a" * 10
    assert ticket_input.clean_text(None, 10) == ""


def test_normalizers():
    assert ticket_input.normalize_language("roman urdu") == "ur-Latn"
    assert ticket_input.normalize_language("xx") == "en"
    assert ticket_input.normalize_priority("High") == TicketPriority.HIGH
    assert ticket_input.normalize_priority(None) == TicketPriority.NORMAL
