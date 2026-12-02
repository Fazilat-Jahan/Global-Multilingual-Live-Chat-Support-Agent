"""Regressions from the Phase 20 live gate (Groq gpt-oss-120b).

1. A Roman Urdu question got a Devanagari reply; the guardrail correctly
   tripped, but the retry named the detector's code `id` and the model then
   answered in Indonesian. The reminder now quotes the customer's words and
   names a code only for non-Latin scripts.
2. The retry restarted the whole turn from Triage, re-running tools and
   losing what the first attempt produced (a just-created ticket number).
   It now resumes from the failed run: same agent, its tool results and the
   rejected reply, so only the wording is redone.
"""

from dataclasses import dataclass
from typing import Any

import pytest
from agents import Agent

from backend.guardrails import runner
from backend.guardrails.context import SupportContext
from backend.guardrails.runner import language_retry_reminder
from backend.guardrails.security import detect_language


def test_roman_urdu_retry_quotes_the_customer_and_names_no_latin_code():
    text = "Aapki return policy kya hai?"
    reminder = language_retry_reminder(text, detect_language(text))
    assert '"Aapki return policy kya hai?"' in reminder
    assert "language code" not in reminder
    assert "Roman Urdu stays Roman Urdu" in reminder


def test_non_latin_script_retry_names_the_reliable_code():
    reminder = language_retry_reminder("آپ کی واپسی کی پالیسی کیا ہے؟", "ur")
    assert "language code 'ur'" in reminder
    assert "واپسی" in reminder


def test_quote_is_bounded_and_single_line():
    reminder = language_retry_reminder("line one\nline two " + "x" * 1000, "en")
    assert "\n" not in reminder
    assert len(reminder) < 600


def test_missing_language_still_produces_a_usable_reminder():
    assert "exactly that language and script" in language_retry_reminder("", None)


@dataclass
class _Item:
    payload: dict[str, Any]

    def to_input_item(self) -> dict[str, Any]:
        return self.payload


@dataclass
class _RunData:
    input: Any
    new_items: list[_Item]
    last_agent: Agent


TRIAGE = Agent(name="Triage Agent")
ESCALATION = Agent(name="Escalation Agent")
TOOL_CALL = {"type": "function_call", "call_id": "call_1", "name": "create_support_ticket", "arguments": "{}"}
TOOL_RESULT = {"type": "function_call_output", "call_id": "call_1", "output": "TICKET_CREATED: T-000216"}
REJECTED = {"role": "assistant", "content": "آپ کا ٹکٹ T-000216 ہے"}


def test_retry_resumes_from_the_agent_and_items_of_the_failed_run():
    data = _RunData(
        "Mujhe insaan se baat karni hai", [_Item(TOOL_CALL), _Item(TOOL_RESULT), _Item(REJECTED)], ESCALATION
    )
    agent, start = runner._retry_start(TRIAGE, "ignored", data)
    assert agent is ESCALATION
    assert start == [{"role": "user", "content": "Mujhe insaan se baat karni hai"}, TOOL_CALL, TOOL_RESULT, REJECTED]


def test_retry_without_run_data_restarts_the_turn():
    agent, start = runner._retry_start(TRIAGE, "hello", None)
    assert agent is TRIAGE and start == [{"role": "user", "content": "hello"}]


@pytest.mark.asyncio
async def test_retry_runs_the_failed_runs_agent_with_the_reminder_last(monkeypatch: pytest.MonkeyPatch):
    seen: dict[str, Any] = {}

    class _Result:
        last_agent = ESCALATION
        final_output = "Aapka ticket T-000216 hai."

    async def fake_run(agent: Agent, input: list, **_kwargs: Any) -> _Result:
        seen["agent"], seen["input"] = agent, input
        return _Result()

    monkeypatch.setattr(runner.Runner, "run", fake_run)
    context = SupportContext(session_id="s", latest_user_message="Mujhe insaan se baat karni hai")
    data = _RunData([{"role": "user", "content": "Mujhe insaan se baat karni hai"}], [_Item(TOOL_RESULT)], ESCALATION)
    outcome = await runner._retry_for_language(TRIAGE, "ignored", context, "id", data)

    assert outcome is not None and "T-000216" in outcome.output_text
    assert seen["agent"] is ESCALATION
    assert seen["input"][1] == TOOL_RESULT  # the tool is not run again; its result is reused
    assert "Roman Urdu stays Roman Urdu" in seen["input"][-1]["content"]
