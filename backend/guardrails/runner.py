"""Orchestration wrapper around Runner.run() / Runner.run_streamed() that
enforces the guardrail contract end to end: catches tripwires, converts them
into safe customer-facing messages, and attempts one corrective retry for a
language-consistency violation before falling back to a safe block. Every
Runner call goes through DEFAULT_RUN_CONFIG so transient Gemini failures
(5xx, network errors) are retried at the model layer instead of surfacing
straight to the customer (see backend/model_provider.py).

run_turn() is used by the Phase 3-5 CLI harnesses (single result, no
incremental events). stream_turn() is what backend.websocket.handler (Phase
6) uses — it yields StreamEvent objects mapped to the WebSocket protocol as
the run progresses, ending with one "outcome" event carrying the same
TurnOutcome for persistence.
"""

import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from agents import (
    Agent,
    AgentUpdatedStreamEvent,
    InputGuardrailTripwireTriggered,
    OutputGuardrailTripwireTriggered,
    RawResponsesStreamEvent,
    RunItemStreamEvent,
    Runner,
    RunResult,
)

from backend.guardrails.context import SupportContext
from backend.guardrails.output import LATIN_SCRIPT_LANGS
from backend.guardrails.security import SAFE_BLOCKED_MESSAGE, SAFE_ERROR_MESSAGE
from backend.llm.fallback_model import AllProvidersUnavailable, ProviderSwitchEvent, TurnLLMUsage, current_turn_llm
from backend.model_provider import DEFAULT_RUN_CONFIG, degraded_message_for
from backend.observability import metrics

logger = logging.getLogger(__name__)

# Chat Completions streaming occasionally ends a turn early under upstream
# load without raising an error at all (no tripwire, no exception) — the
# runner-managed retry above can't catch this because nothing failed from
# its point of view. This is a last-resort heuristic safety net: if the
# final text doesn't end on a sentence boundary, ask the same agent to
# finish the thought and stream the continuation into the same message
# before completing the turn.
_COMPLETE_ENDINGS = tuple(".!?…\"'”’)]}`。!?:")
_MAX_CONTINUATION_ATTEMPTS = 1


def _looks_incomplete(text: str) -> bool:
    stripped = text.rstrip()
    return bool(stripped) and not stripped.endswith(_COMPLETE_ENDINGS)


async def _continue_incomplete_output(
    agent: Agent, input: str | list, context: SupportContext, partial_text: str
) -> str | None:
    conversation = (input if isinstance(input, list) else [{"role": "user", "content": input}]) + [
        {"role": "assistant", "content": partial_text},
        {
            "role": "user",
            "content": (
                "(System reminder: your previous reply was cut off mid-sentence. Continue it "
                "naturally from exactly where it stopped. Do not repeat any of the text above, "
                "do not restart the sentence, and do not add a greeting — output only the "
                "missing continuation, in the same language.)"
            ),
        },
    ]
    logger.info("Runner.run (continuation) starting for session %s", context.session_id)
    try:
        result = await Runner.run(agent, conversation, context=context, run_config=DEFAULT_RUN_CONFIG)
    except (InputGuardrailTripwireTriggered, OutputGuardrailTripwireTriggered):
        logger.info("Runner.run (continuation) blocked by guardrail for session %s", context.session_id)
        return None
    logger.info("Runner.run (continuation) completed for session %s", context.session_id)
    continuation = result.final_output if isinstance(result.final_output, str) else str(result.final_output)
    return continuation.strip() or None


@dataclass
class TurnOutcome:
    final_agent: Agent
    output_text: str
    blocked: bool
    block_reason: str | None
    run_result: RunResult | None


async def run_turn(agent: Agent, message: str, context: SupportContext, history: list | None = None) -> TurnOutcome:
    """Runs one turn. If `history` is given (e.g. reloaded from Postgres
    after a reconnect), the turn resumes from that prior context instead of
    starting a fresh conversation.
    """
    current_turn_llm.set(TurnLLMUsage())
    input = [*history, {"role": "user", "content": message}] if history else message
    return await _run_turn_with_input(agent, input, context)


async def continue_turn(previous_result: RunResult, message: str, context: SupportContext) -> TurnOutcome:
    next_input = previous_result.to_input_list() + [{"role": "user", "content": message}]
    return await _run_turn_with_input(previous_result.last_agent, next_input, context)


async def _run_turn_with_input(agent: Agent, input, context: SupportContext) -> TurnOutcome:
    context.latest_user_message = input if isinstance(input, str) else _last_user_text(input)

    logger.info("Runner.run starting for session %s (agent=%s)", context.session_id, agent.name)
    try:
        result = await Runner.run(agent, input, context=context, run_config=DEFAULT_RUN_CONFIG)
        logger.info("Runner.run completed for session %s (agent=%s)", context.session_id, agent.name)
    except InputGuardrailTripwireTriggered as exc:
        info = exc.guardrail_result.output.output_info or {}
        safe_message = info.get("safe_message", SAFE_BLOCKED_MESSAGE)
        return TurnOutcome(agent, safe_message, True, info.get("reason", "input_blocked"), None)
    except OutputGuardrailTripwireTriggered as exc:
        info = exc.guardrail_result.output.output_info or {}
        reason = info.get("reason", "output_blocked")

        if reason == "language_mismatch":
            retried = await _retry_for_language(
                agent, input, context, info.get("expected_language"), getattr(exc, "run_data", None)
            )
            if retried is not None:
                return retried

        return TurnOutcome(agent, SAFE_ERROR_MESSAGE, True, reason, None)
    except AllProvidersUnavailable:
        # Spec 6.1.1: only when every provider is unavailable does the
        # customer see the degraded message.
        logger.error("All LLM providers unavailable for session %s", context.session_id)
        return TurnOutcome(agent, degraded_message_for(context.latest_user_message), True, "llm_unavailable", None)
    except Exception:
        logger.exception("Unhandled error during agent turn for session %s", context.session_id)
        return TurnOutcome(agent, SAFE_ERROR_MESSAGE, True, "internal_error", None)

    final_text = result.final_output
    if isinstance(final_text, str) and _looks_incomplete(final_text):
        continuation = await _continue_incomplete_output(agent, input, context, final_text)
        if continuation:
            joiner = "" if final_text.endswith((" ", "\n")) else " "
            final_text = final_text + joiner + continuation

    return TurnOutcome(result.last_agent, final_text, False, None, result)


_RETRY_QUOTE_CHARS = 300


def language_retry_reminder(customer_text: str, expected_language: str | None) -> str:
    """The corrective message for a language-mismatch retry.

    It quotes the customer's own words instead of trusting the detector's
    code: for Latin-script text the code is unreliable (langdetect reads
    Roman Urdu "Aapki return policy kya hai?" as `id`, and naming `id` made
    the model answer in Indonesian). A code is named only for non-Latin
    scripts, where detection is reliable.
    """
    quoted = " ".join(customer_text.split())[:_RETRY_QUOTE_CHARS]
    code = (
        f" (language code '{expected_language}')"
        if expected_language and expected_language not in LATIN_SCRIPT_LANGS
        else ""
    )
    return (
        "(System reminder: your previous reply was not in the language the customer is writing in. "
        f'The customer wrote: "{quoted}". Respond again in exactly that language and script{code}. '
        "Roman Urdu stays Roman Urdu in Latin letters.)"
    )


def _retry_start(agent: Agent, input, run_data: Any) -> tuple[Agent, list]:
    """Where a language retry resumes. With the failed run's data it resumes
    from the agent that wrote the rejected reply, keeping that run's tool
    calls and results and the rejected reply itself, so tools are not run
    again and facts such as a just-created ticket number survive the
    rewrite. Without it (older SDK paths) the turn restarts from `input`."""
    if run_data is not None and getattr(run_data, "new_items", None) is not None:
        original = run_data.input
        start = original if isinstance(original, list) else [{"role": "user", "content": original}]
        return run_data.last_agent, [*start, *(item.to_input_item() for item in run_data.new_items)]
    return agent, input if isinstance(input, list) else [{"role": "user", "content": input}]


async def _retry_for_language(
    agent: Agent, input, context: SupportContext, expected_language: str | None, run_data: Any = None
):
    retry_agent, start = _retry_start(agent, input, run_data)
    corrective_input = [
        *start,
        {"role": "user", "content": language_retry_reminder(context.latest_user_message or "", expected_language)},
    ]
    logger.info("Runner.run (language retry) starting for session %s (agent=%s)", context.session_id, retry_agent.name)
    try:
        result = await Runner.run(retry_agent, corrective_input, context=context, run_config=DEFAULT_RUN_CONFIG)
    except (InputGuardrailTripwireTriggered, OutputGuardrailTripwireTriggered):
        logger.info("Runner.run (language retry) blocked by guardrail for session %s", context.session_id)
        return None
    logger.info("Runner.run (language retry) completed for session %s", context.session_id)
    return TurnOutcome(result.last_agent, result.final_output, False, None, result)


def _last_user_text(input_list: list) -> str:
    for item in reversed(input_list):
        content = item.get("content") if isinstance(item, dict) else None
        if isinstance(content, str):
            return content
    return ""


@dataclass
class StreamEvent:
    """A protocol-shaped event yielded by stream_turn(). kind="outcome" is an
    internal sentinel carrying the final TurnOutcome for persistence — the
    WebSocket handler must not forward it to the client.
    """

    kind: str
    payload: dict[str, Any]


def _build_input(message: str, history: list | None) -> str | list:
    return [*history, {"role": "user", "content": message}] if history else message


async def stream_turn(
    agent: Agent, message: str, context: SupportContext, history: list | None = None
) -> AsyncIterator[StreamEvent]:
    """Streams one turn as protocol-shaped events: agent_started,
    agent_handoff, tool_started, tool_completed, response_delta,
    response_completed, escalation — ending with an "outcome" sentinel.
    """
    current_turn_llm.set(TurnLLMUsage())
    input = _build_input(message, history)
    context.latest_user_message = message

    current_agent_name = agent.name
    yield StreamEvent("agent_started", {"agent": current_agent_name})

    pending_tool_calls: dict[str, str] = {}

    logger.info("Runner.run_streamed starting for session %s (agent=%s)", context.session_id, agent.name)
    try:
        result = Runner.run_streamed(agent, input, context=context, run_config=DEFAULT_RUN_CONFIG)
        logger.info("Runner.run_streamed object created for session %s; awaiting stream_events()", context.session_id)
        sdk_event_count = 0
        async for event in result.stream_events():
            sdk_event_count += 1
            logger.info(
                "SDK stream_events() yielded event #%d for session %s: %s",
                sdk_event_count,
                context.session_id,
                type(event).__name__,
            )
            if isinstance(event, AgentUpdatedStreamEvent):
                new_name = event.new_agent.name
                if new_name != current_agent_name:
                    yield StreamEvent("agent_handoff", {"from": current_agent_name, "to": new_name})
                    current_agent_name = new_name

            elif isinstance(event, RunItemStreamEvent):
                if event.name == "tool_called":
                    tool_name = getattr(event.item, "tool_name", None) or "tool"
                    call_id = getattr(event.item, "call_id", None)
                    if call_id:
                        pending_tool_calls[call_id] = tool_name
                    logger.info("Tool call starting for session %s: %s", context.session_id, tool_name)
                    yield StreamEvent("tool_started", {"tool": tool_name, "agent": current_agent_name})
                elif event.name == "tool_output":
                    call_id = getattr(event.item, "call_id", None)
                    tool_name = pending_tool_calls.pop(call_id, "tool") if call_id else "tool"
                    output = getattr(event.item, "output", "")
                    logger.info("Tool call completed for session %s: %s", context.session_id, tool_name)
                    yield StreamEvent(
                        "tool_completed",
                        {"tool": tool_name, "agent": current_agent_name, "result": str(output)[:500]},
                    )

            elif isinstance(event, RawResponsesStreamEvent):
                data = event.data
                if isinstance(data, ProviderSwitchEvent):
                    # Spec 6.1.1: the provider failed mid-answer; the client
                    # clears the partial text and the next provider streams
                    # a fresh answer.
                    yield StreamEvent("response_retracted", {"reason": "provider_switch", "replacement": ""})
                elif getattr(data, "type", None) == "response.output_text.delta":
                    yield StreamEvent("response_delta", {"delta": data.delta, "agent": current_agent_name})

        logger.info(
            "SDK stream_events() exhausted normally for session %s (%d events)", context.session_id, sdk_event_count
        )

    except InputGuardrailTripwireTriggered as exc:
        info = exc.guardrail_result.output.output_info or {}
        safe_message = info.get("safe_message", SAFE_BLOCKED_MESSAGE)
        metrics.guardrail_triggers_total.labels(type="input", rule=info.get("reason", "input_blocked")).inc()
        yield StreamEvent("response_delta", {"delta": safe_message, "agent": current_agent_name})
        yield StreamEvent("response_completed", {"agent": current_agent_name, "text": safe_message})
        yield StreamEvent(
            "outcome",
            {"outcome": TurnOutcome(agent, safe_message, True, info.get("reason", "input_blocked"), None)},
        )
        return
    except OutputGuardrailTripwireTriggered as exc:
        info = exc.guardrail_result.output.output_info or {}
        reason = info.get("reason", "output_blocked")
        metrics.guardrail_triggers_total.labels(type="output", rule=reason).inc()

        # Spec 9.2: the streamed content that reached the client before the
        # guardrail tripped must be retracted — emit response_retracted so the
        # frontend swaps it with safe replacement text. The blocked content is
        # logged server-side for audit but never persisted.
        blocked_output = exc.guardrail_result.agent_output or ""
        logger.warning(
            "Output guardrail blocked response for session %s (reason=%s, "
            "blocked_length=%d). Blocked content logged but not persisted.",
            context.session_id,
            reason,
            len(str(blocked_output)),
        )

        if reason == "language_mismatch":
            retried = await _retry_for_language(
                agent, input, context, info.get("expected_language"), getattr(exc, "run_data", None)
            )
            if retried is not None:
                # Retract the bad-language content already streamed, then
                # emit the retry as a fresh message.
                yield StreamEvent(
                    "response_retracted",
                    {"reason": reason, "replacement": retried.output_text},
                )
                yield StreamEvent("response_delta", {"delta": retried.output_text, "agent": retried.final_agent.name})
                yield StreamEvent(
                    "response_completed", {"agent": retried.final_agent.name, "text": retried.output_text}
                )
                yield StreamEvent("outcome", {"outcome": retried})
                return

        replacement = SAFE_ERROR_MESSAGE
        yield StreamEvent("response_retracted", {"reason": reason, "replacement": replacement})
        yield StreamEvent("response_completed", {"agent": current_agent_name, "text": replacement})
        yield StreamEvent("outcome", {"outcome": TurnOutcome(agent, replacement, True, reason, None)})
        return
    except AllProvidersUnavailable:
        logger.error("All LLM providers unavailable for session %s", context.session_id)
        degraded = degraded_message_for(message)
        yield StreamEvent("response_delta", {"delta": degraded, "agent": current_agent_name})
        # `degraded` tells the widget to offer the deterministic ticket form.
        yield StreamEvent("response_completed", {"agent": current_agent_name, "text": degraded, "degraded": True})
        yield StreamEvent("outcome", {"outcome": TurnOutcome(agent, degraded, True, "llm_unavailable", None)})
        return
    except Exception:
        # A transient provider failure (e.g. Gemini 5xx/network drop) that
        # exhausted DEFAULT_RUN_CONFIG's retries, or any other unexpected
        # error. Caught here (rather than only in the WebSocket handler) so
        # the turn still ends with a terminal event + outcome — otherwise
        # stream_message() never persists the assistant reply and the user's
        # message is silently dropped from conversation history.
        logger.exception("Unhandled error during agent turn for session %s", context.session_id)
        yield StreamEvent("response_delta", {"delta": SAFE_ERROR_MESSAGE, "agent": current_agent_name})
        yield StreamEvent("response_completed", {"agent": current_agent_name, "text": SAFE_ERROR_MESSAGE})
        yield StreamEvent(
            "outcome",
            {"outcome": TurnOutcome(agent, SAFE_ERROR_MESSAGE, True, "internal_error", None)},
        )
        return

    final_text = result.final_output if isinstance(result.final_output, str) else str(result.final_output)
    final_agent = result.last_agent

    if _looks_incomplete(final_text):
        continuation = await _continue_incomplete_output(agent, input, context, final_text)
        if continuation:
            joiner = "" if final_text.endswith((" ", "\n")) else " "
            yield StreamEvent("response_delta", {"delta": joiner + continuation, "agent": final_agent.name})
            final_text = final_text + joiner + continuation

    yield StreamEvent("response_completed", {"agent": final_agent.name, "text": final_text})

    # Spec 12: `escalation` is sent when this turn created (or found) a
    # ticket, carrying its number; the client shows the EscalationCard.
    if context.escalation_ticket_number:
        metrics.escalations_total.labels(reason="ticket").inc()
        yield StreamEvent(
            "escalation",
            {
                "agent": final_agent.name,
                "ticket_number": context.escalation_ticket_number,
                "email": context.escalation_customer_email,
            },
        )

    yield StreamEvent("outcome", {"outcome": TurnOutcome(final_agent, final_text, False, None, result)})
