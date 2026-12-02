"""FallbackChatModel: one Agents SDK `Model` over an ordered provider chain
(spec 6.1, 6.1.1).

Not routing: handoffs, tools and guardrails are untouched. Each model call
goes to the first provider that is healthy (provider_health) and within its
RPM/RPD budget. Failover is fast:

- 429 (quota or rate limit), 401/403, 404 → recorded, next provider at once
- timeout / 5xx / connection error → one quick retry (300 ms) on the same
  provider, then recorded and the next provider
- 400 → next provider for this call only (provider not marked unhealthy)

Every underlying model is an `OpenAIChatCompletionsModel` (Chat Completions,
never the Responses API), built lazily so importing never needs a key.
ModelSettings fields a provider rejects are stripped per provider (FLAGS),
and tool-call IDs are normalized to provider-neutral strings so a turn can
continue on a different provider.

When no provider can answer, AllProvidersUnavailable is raised; the runner
turns it into the degraded message.
"""

import asyncio
import contextvars
import dataclasses
import logging
import re
import uuid
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import TYPE_CHECKING, Any

import httpx
import openai
from agents import (
    AsyncOpenAI,
    FunctionTool,
    Model,
    ModelResponse,
    ModelSettings,
    ModelTracing,
    OpenAIChatCompletionsModel,
)
from openai.types.responses import ResponseFunctionToolCall

from backend.config import get_settings
from backend.llm import provider_health
from backend.llm.provider_config import ProviderChain, ProviderConfig, load_provider_chain
from backend.llm.provider_health import FailureKind
from backend.observability import metrics

if TYPE_CHECKING:
    from agents import AgentOutputSchemaBase, Handoff, Tool, TResponseInputItem
    from agents.items import TResponseStreamEvent
    from openai.types.responses.response_prompt_param import ResponsePromptParam

logger = logging.getLogger(__name__)

QUICK_RETRY_DELAY_SECONDS = 0.3
CALL_TIMEOUT_SECONDS = 30.0
# Spec 6.1.1 time-to-first-token limits (seconds between stream events until
# the first text delta).
PRIMARY_TTFT_SECONDS = 8.0
FALLBACK_TTFT_SECONDS = 10.0
# Errors that mean "this provider failed this call" (anything else is a bug
# in our request or code and propagates).
EMPTY_RESPONSE = "empty_response"
PROVIDER_ERRORS = (openai.APIStatusError, openai.APITimeoutError, openai.APIConnectionError, httpx.TimeoutException)

_SAFE_CALL_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


@dataclasses.dataclass
class TurnLLMUsage:
    """Which provider/model answered the latest model call of this turn
    (spec 6.1.1: stored as metadata.llm_provider / llm_model)."""

    provider: str | None = None
    model: str | None = None


# Set to a fresh TurnLLMUsage by the runner at the start of every turn. The
# Agents SDK runs streamed turns in a child task, which copies the context
# but shares this mutable holder, so the model's writes are visible to the
# turn's caller.
current_turn_llm: contextvars.ContextVar[TurnLLMUsage | None] = contextvars.ContextVar("current_turn_llm", default=None)


_background_tasks: set[asyncio.Task[None]] = set()


def _spawn(coro: Coroutine[Any, Any, Any]) -> None:
    """Run usage/alert bookkeeping in the background (never delays or
    breaks the customer's turn). Unit tests replace this hook."""
    task = asyncio.get_running_loop().create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


def _after_success(provider: ProviderConfig, primary: ProviderConfig, input_tokens: int, output_tokens: int) -> None:
    from backend.services import llm_alert_service, llm_usage_service

    _spawn(
        llm_usage_service.record_llm_call(
            provider.name, provider.model, succeeded=True, input_tokens=input_tokens, output_tokens=output_tokens
        )
    )
    _spawn(llm_alert_service.note_served(provider.name, primary.name))


def _after_failure(provider: ProviderConfig, outcome: provider_health.FailureOutcome) -> None:
    from backend.services import llm_alert_service, llm_usage_service

    _spawn(llm_usage_service.record_llm_call(provider.name, provider.model, succeeded=False))
    if outcome.alert:
        _spawn(llm_alert_service.send_provider_alert(outcome.kind.value, provider.name))


def _usage_tokens(usage: object) -> tuple[int, int]:
    return int(getattr(usage, "input_tokens", 0) or 0), int(getattr(usage, "output_tokens", 0) or 0)


def _record_served(provider: ProviderConfig) -> None:
    metrics.llm_requests_total.labels(provider=provider.name, model=provider.model, status="success").inc()
    usage = current_turn_llm.get()
    if usage is not None:
        usage.provider, usage.model = provider.name, provider.model


def _record_failed_call(provider: ProviderConfig, kind: str) -> None:
    metrics.llm_requests_total.labels(provider=provider.name, model=provider.model, status=kind).inc()


def _record_failover(previous: ProviderConfig, current: ProviderConfig, reason: str) -> None:
    metrics.llm_failover_total.labels(**{"from": previous.name, "to": current.name, "reason": reason}).inc()


class AllProvidersUnavailable(RuntimeError):
    """No provider in the chain could answer this call."""


@dataclasses.dataclass(frozen=True)
class ProviderSwitchEvent:
    """Marker yielded into the model stream when a provider failed after
    text was streamed; the next provider restarts the step. The Agents SDK
    passes unknown events through as RawResponsesStreamEvent."""

    type: str = "llm.provider_switch"


ModelFactory = Callable[[ProviderConfig], Model]


def _default_model_factory(provider: ProviderConfig) -> Model:
    # Imported here to avoid a cycle (model_provider builds chat_model from this module).
    from backend.model_provider import build_traced_http_client

    client = AsyncOpenAI(
        api_key=provider.api_key,
        base_url=provider.base_url,
        http_client=build_traced_http_client(f"llm-{provider.name}", CALL_TIMEOUT_SECONDS),
    )
    return OpenAIChatCompletionsModel(model=provider.model, openai_client=client)


def shape_model_settings(settings: ModelSettings, provider: ProviderConfig) -> ModelSettings:
    """Strip/override ModelSettings fields this provider rejects (FLAGS)."""
    changes: dict[str, object] = {}
    if not provider.supports_parallel_tool_calls:
        changes["parallel_tool_calls"] = None
    if not provider.supports_temperature:
        changes["temperature"] = None
    elif provider.temperature is not None:
        changes["temperature"] = provider.temperature
    if provider.max_output_tokens is not None:
        changes["max_tokens"] = provider.max_output_tokens
    return dataclasses.replace(settings, **changes) if changes else settings


def shape_tools(tools: list["Tool"], provider: ProviderConfig) -> list["Tool"]:
    if provider.supports_strict_schema:
        return tools
    return [
        dataclasses.replace(tool, strict_json_schema=False) if isinstance(tool, FunctionTool) else tool
        for tool in tools
    ]


def shape_handoffs(handoffs: "list[Handoff]", provider: ProviderConfig) -> "list[Handoff]":
    """Handoffs are tools on the wire too: providers flagged `no_strict_schema`
    (e.g. Groq) reject `strict: true` with empty `properties`, which is what
    every handoff sends. The shared Handoff objects are never mutated."""
    if provider.supports_strict_schema:
        return handoffs
    return [dataclasses.replace(handoff, strict_json_schema=False) for handoff in handoffs]


def strip_reasoning(input: "str | list[TResponseInputItem]") -> "str | list[TResponseInputItem]":
    """Drop earlier steps' reasoning items before a provider call.

    The Chat Completions converter replays them as the assistant message's
    `reasoning` field. That text belongs to the step (and often the agent and
    provider) that produced it: after a handoff, gpt-oss on Groq read Triage's
    "no reply needed, just handoff" (and its "language: Hindi" guess for
    Roman Urdu) and then refused to call search_knowledge_base on every try
    (`tool_use_failed`); with the field removed it searched every time. The
    reply itself never depends on earlier reasoning, so the input sent to
    any provider is reasoning-free (provider-neutral, like the call IDs).
    """
    if isinstance(input, str):
        return input
    return [item for item in input if not (isinstance(item, dict) and item.get("type") == "reasoning")]


def is_empty_output(items: list[Any]) -> bool:
    """True when a model step produced nothing usable: no tool/handoff call
    and no non-blank text (e.g. gpt-oss spending the whole step on
    reasoning). Such a step must never become an empty customer reply."""
    for item in items:
        if isinstance(item, ResponseFunctionToolCall) or getattr(item, "type", None) == "function_call":
            return False
        for part in getattr(item, "content", None) or []:
            if (getattr(part, "text", None) or "").strip():
                return False
    return True


def normalize_tool_call_ids(response: ModelResponse) -> ModelResponse:
    """Replace empty/odd tool-call IDs with `call_<hex>` so any provider
    accepts them when the turn continues elsewhere."""
    for i, item in enumerate(response.output):
        if isinstance(item, ResponseFunctionToolCall) and not _SAFE_CALL_ID.match(item.call_id or ""):
            response.output[i] = item.model_copy(update={"call_id": f"call_{uuid.uuid4().hex[:24]}"})
    return response


class FallbackChatModel(Model):
    def __init__(
        self,
        chain_loader: Callable[[], ProviderChain] | None = None,
        model_factory: ModelFactory | None = None,
    ) -> None:
        self._chain_loader = chain_loader or (lambda: load_provider_chain(get_settings()))
        self._model_factory = model_factory or _default_model_factory
        self._chain: tuple[ProviderConfig, ...] | None = None
        self._models: dict[int, Model] = {}

    @property
    def providers(self) -> tuple[ProviderConfig, ...]:
        if self._chain is None:
            self._chain = self._chain_loader().active
        return self._chain

    @property
    def model_name(self) -> str:
        """Primary model name (logs, structural tests)."""
        return self.providers[0].model if self.providers else ""

    def _model_for(self, provider: ProviderConfig) -> Model:
        if provider.index not in self._models:
            self._models[provider.index] = self._model_factory(provider)
        return self._models[provider.index]

    async def _usable(self, provider: ProviderConfig) -> bool:
        if not provider.api_key:
            return False
        if not await provider_health.is_available(provider):
            logger.info("llm_provider_skipped: %s unavailable (cooling/open)", provider.name)
            return False
        if not await provider_health.try_consume_budget(provider):
            logger.info("llm_provider_skipped: %s over its RPM/RPD budget", provider.name)
            return False
        return True

    async def get_response(
        self,
        system_instructions: str | None,
        input: "str | list[TResponseInputItem]",
        model_settings: ModelSettings,
        tools: "list[Tool]",
        output_schema: "AgentOutputSchemaBase | None",
        handoffs: "list[Handoff]",
        tracing: ModelTracing,
        *,
        previous_response_id: str | None,
        conversation_id: str | None,
        prompt: "ResponsePromptParam | None",
    ) -> ModelResponse:
        previous: ProviderConfig | None = None
        reason = ""
        for provider in self.providers:
            if not await self._usable(provider):
                if previous is None:
                    previous, reason = provider, "unavailable"
                continue
            if previous is not None:
                logger.warning("llm_failover: %s -> %s (%s)", previous.name, provider.name, reason)
                _record_failover(previous, provider, reason)
            model = self._model_for(provider)
            retried = False
            while True:
                try:
                    response = await model.get_response(
                        system_instructions,
                        strip_reasoning(input),
                        shape_model_settings(model_settings, provider),
                        shape_tools(tools, provider),
                        output_schema,
                        shape_handoffs(handoffs, provider),
                        tracing,
                        previous_response_id=None,
                        conversation_id=None,
                        prompt=prompt,
                    )
                except PROVIDER_ERRORS as exc:
                    if provider_health.classify_error(exc) == FailureKind.TRANSIENT and not retried:
                        retried = True
                        await asyncio.sleep(QUICK_RETRY_DELAY_SECONDS)
                        continue
                    outcome = await provider_health.record_failure(provider, exc)
                    _record_failed_call(provider, outcome.kind.value)
                    _after_failure(provider, outcome)
                    logger.warning(
                        "llm_provider_call_failed: %s kind=%s (%s code=%s)",
                        provider.name,
                        outcome.kind.value,
                        type(exc).__name__,
                        # The provider's error code only (e.g. tool_use_failed);
                        # never the body, which can echo customer text.
                        getattr(exc, "code", None),
                    )
                    previous, reason = provider, outcome.kind.value
                    break
                if is_empty_output(response.output):
                    # Model flakiness, not provider health: retry once, then
                    # the next provider for this call only.
                    _record_failed_call(provider, EMPTY_RESPONSE)
                    logger.warning("llm_provider_empty_response: %s retried=%s", provider.name, retried)
                    if not retried:
                        retried = True
                        continue
                    previous, reason = provider, EMPTY_RESPONSE
                    break
                await provider_health.record_success(provider)
                _record_served(provider)
                _after_success(provider, self.providers[0], *_usage_tokens(response.usage))
                logger.info("llm_response: provider=%s model=%s", provider.name, provider.model)
                return normalize_tool_call_ids(response)
        logger.error("llm_all_providers_unavailable")
        raise AllProvidersUnavailable("no LLM provider could answer")

    async def stream_response(
        self,
        system_instructions: str | None,
        input: "str | list[TResponseInputItem]",
        model_settings: ModelSettings,
        tools: "list[Tool]",
        output_schema: "AgentOutputSchemaBase | None",
        handoffs: "list[Handoff]",
        tracing: ModelTracing,
        *,
        previous_response_id: str | None,
        conversation_id: str | None,
        prompt: "ResponsePromptParam | None",
    ) -> AsyncIterator["TResponseStreamEvent"]:
        """Streams from the first usable provider (spec 6.1.1).

        A failure (or time-to-first-token timeout) before any text delta was
        sent switches silently to the next provider. A failure after text was
        streamed yields a ProviderSwitchEvent (the runner sends
        `response_retracted{reason:"provider_switch"}`) and the same step is
        re-run on the next provider, streaming fresh deltas.
        """
        previous: ProviderConfig | None = None
        reason = ""
        for position, provider in enumerate(self.providers):
            if not await self._usable(provider):
                if previous is None:
                    previous, reason = provider, "unavailable"
                continue
            if previous is not None:
                logger.warning("llm_failover: %s -> %s (stream, %s)", previous.name, provider.name, reason)
                _record_failover(previous, provider, reason)
            retried = False
            while True:
                ttft = PRIMARY_TTFT_SECONDS if position == 0 else FALLBACK_TTFT_SECONDS
                stream = self._model_for(provider).stream_response(
                    system_instructions,
                    strip_reasoning(input),
                    shape_model_settings(model_settings, provider),
                    shape_tools(tools, provider),
                    output_schema,
                    shape_handoffs(handoffs, provider),
                    tracing,
                    previous_response_id=None,
                    conversation_id=None,
                    prompt=prompt,
                )
                iterator = stream.__aiter__()
                sent_text = False
                empty = False
                usage: object = None
                try:
                    while True:
                        try:
                            if sent_text:
                                event = await iterator.__anext__()
                            else:
                                event = await asyncio.wait_for(iterator.__anext__(), timeout=ttft)
                        except StopAsyncIteration:
                            break
                        event_type = getattr(event, "type", None)
                        if event_type == "response.output_text.delta":
                            sent_text = True
                        elif event_type == "response.completed":
                            completed = getattr(event, "response", None)
                            if not sent_text and is_empty_output(list(getattr(completed, "output", None) or [])):
                                empty = True  # nothing visible was sent: switch silently
                                break
                            usage = getattr(completed, "usage", None)
                        yield event
                except (*PROVIDER_ERRORS, TimeoutError) as exc:
                    outcome = await provider_health.record_failure(provider, exc)
                    _record_failed_call(provider, outcome.kind.value)
                    _after_failure(provider, outcome)
                    logger.warning(
                        "llm_provider_stream_failed: %s kind=%s mid_stream=%s",
                        provider.name,
                        outcome.kind.value,
                        sent_text,
                    )
                    if sent_text:
                        yield ProviderSwitchEvent()
                    previous, reason = provider, outcome.kind.value
                    break
                finally:
                    aclose = getattr(iterator, "aclose", None)
                    if aclose is not None:
                        await aclose()
                if empty:
                    _record_failed_call(provider, EMPTY_RESPONSE)
                    logger.warning("llm_provider_empty_response: %s retried=%s (stream)", provider.name, retried)
                    if not retried:
                        retried = True
                        continue
                    previous, reason = provider, EMPTY_RESPONSE
                    break
                await provider_health.record_success(provider)
                _record_served(provider)
                _after_success(provider, self.providers[0], *_usage_tokens(usage))
                logger.info("llm_response: provider=%s model=%s (stream)", provider.name, provider.model)
                return
        logger.error("llm_all_providers_unavailable")
        raise AllProvidersUnavailable("no LLM provider could answer")
