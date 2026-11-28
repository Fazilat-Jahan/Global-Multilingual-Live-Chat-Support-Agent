"""Tool input guardrails: deterministic validation that runs before a tool
body executes (spec §8). The LLM requests; the backend decides."""

import json

from agents import ToolGuardrailFunctionOutput, ToolInputGuardrailData, tool_input_guardrail

from backend.config import get_settings
from backend.guardrails.ticket_input import InvalidEmail, clean_text, validate_customer_email


def _parse_args(data: ToolInputGuardrailData) -> dict:
    try:
        parsed = json.loads(data.context.tool_arguments)
    except (json.JSONDecodeError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


@tool_input_guardrail
async def validate_ticket_input(data: ToolInputGuardrailData) -> ToolGuardrailFunctionOutput:
    """Spec 7.3 step 1 / 8: before create_support_ticket runs, the
    customer's email must pass syntax + domain deliverability checks
    (DNS lookup, EMAIL_CHECK_DELIVERABILITY) and the issue must be present.
    Rejections are structured results the agent knows how to handle.
    Other fields are normalized in the tool body (ticket_input)."""
    args = _parse_args(data)
    try:
        await validate_customer_email(
            args.get("customer_email"), check_deliverability=get_settings().email_check_deliverability
        )
    except InvalidEmail:
        return ToolGuardrailFunctionOutput.reject_content("TICKET_INVALID_EMAIL")
    if not clean_text(args.get("issue_description"), 10) and not clean_text(args.get("summary_for_staff"), 10):
        return ToolGuardrailFunctionOutput.reject_content("TICKET_MISSING_ISSUE")
    return ToolGuardrailFunctionOutput.allow()
