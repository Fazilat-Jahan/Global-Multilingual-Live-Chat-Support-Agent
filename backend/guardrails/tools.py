"""Tool input guardrails: deterministic validation that runs before a tool
body executes (spec §8). The LLM requests; the backend decides."""

import json

from agents import ToolGuardrailFunctionOutput, ToolInputGuardrailData, tool_input_guardrail

_VALID_PRIORITIES = {"low", "normal", "high"}


def _parse_args(data: ToolInputGuardrailData) -> dict:
    try:
        return json.loads(data.context.tool_arguments)
    except (json.JSONDecodeError, TypeError):
        return {}


@tool_input_guardrail
def validate_ticket_input(data: ToolInputGuardrailData) -> ToolGuardrailFunctionOutput:
    """Business-rule + input validation for create_support_ticket: valid
    priority, non-empty reason/summary."""
    args = _parse_args(data)
    reason = str(args.get("reason", "")).strip()
    summary = str(args.get("summary", "")).strip()
    priority = str(args.get("priority", "normal")).strip().lower()

    if not reason or not summary:
        return ToolGuardrailFunctionOutput.reject_content(
            "A support ticket needs both a reason and a summary — please include the details "
            "of the customer's issue before creating the ticket."
        )

    if priority not in _VALID_PRIORITIES:
        return ToolGuardrailFunctionOutput.reject_content(f"Priority must be one of {sorted(_VALID_PRIORITIES)}.")

    return ToolGuardrailFunctionOutput.allow()
