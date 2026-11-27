"""Direct unit tests of the tool guardrail functions themselves. No
LLM/Runner involved; guardrails are plain sync functions.
"""

import json

from agents.tool_context import ToolContext
from agents.tool_guardrails import ToolInputGuardrailData

from backend.agents.triage import triage_agent
from backend.guardrails.context import SupportContext
from backend.guardrails.tools import validate_ticket_input


def _guardrail_data(tool_name: str, customer_id: str | None, args: dict) -> ToolInputGuardrailData:
    tool_context = ToolContext(
        context=SupportContext(session_id="test-session", customer_id=customer_id),
        tool_name=tool_name,
        tool_call_id="call_1",
        tool_arguments=json.dumps(args),
    )
    return ToolInputGuardrailData(context=tool_context, agent=triage_agent)


def test_validate_ticket_input_rejects_empty_summary():
    data = _guardrail_data("create_support_ticket", None, {"reason": "billing", "summary": "", "priority": "normal"})
    result = validate_ticket_input.guardrail_function(data)
    assert result.behavior["type"] == "reject_content"


def test_validate_ticket_input_allows_valid_ticket():
    data = _guardrail_data(
        "create_support_ticket", None, {"reason": "billing", "summary": "customer dispute", "priority": "high"}
    )
    result = validate_ticket_input.guardrail_function(data)
    assert result.behavior["type"] == "allow"
