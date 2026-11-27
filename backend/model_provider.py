"""LLM/embedding client wiring.

No network client is built at import time (CLAUDE.md G17): importing any
backend module must work with GEMINI_API_KEY unset (CI has no secrets). The
clients are created lazily, on first real use, by the cached factories
get_llm_client() / get_embedding_client(); a missing key raises
LLMConfigError only then. Agents get the one model object, `chat_model`,
whose underlying OpenAIChatCompletionsModel is also built on first use.
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator
from functools import lru_cache
from typing import TYPE_CHECKING

import httpx
from agents import (
    AsyncOpenAI,
    Model,
    ModelRetrySettings,
    ModelSettings,
    ModelTracing,
    OpenAIChatCompletionsModel,
    RunConfig,
    retry_policies,
    set_tracing_disabled,
)

from backend.config import get_settings
from backend.observability import metrics

if TYPE_CHECKING:
    from agents import AgentOutputSchemaBase, Handoff, ModelResponse, Tool, TResponseInputItem
    from agents.items import TResponseStreamEvent
    from agents.retry import ModelRetryAdvice, ModelRetryAdviceRequest
    from openai.types.responses.response_prompt_param import ResponsePromptParam

settings = get_settings()
logger = logging.getLogger(__name__)

# Required — otherwise the Agents SDK tries to send traces to OpenAI's
# platform and fails, since we're not using an OpenAI platform key.
set_tracing_disabled(True)

MODEL_NAME = settings.gemini_model_name
GEMINI_OPENAI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"

_START_TIME_EXTENSION_KEY = "traced_request_start"


class LLMConfigError(RuntimeError):
    """Raised when an LLM/embedding call is attempted without its key.

    Never raised at import time — only when a client is actually needed.
    """


def build_traced_http_client(label: str, timeout_seconds: float) -> httpx.AsyncClient:
    """An httpx.AsyncClient with request/response logging hooks, for every
    outbound call to Gemini's OpenAI-compatible endpoint.

    This exists because the OpenAI SDK's own retry/streaming machinery
    (agents.Runner.run_streamed) makes an unknown number of HTTP calls per
    turn (initial call, per-handoff, per-tool-continuation, per-retry) with
    zero visibility from our side otherwise — a client-level `timeout` bounds
    how long any single call can hang, but doesn't tell us WHICH call, or
    whether the request was even sent vs. still waiting on a response. The
    "response" hook fires once headers are received (not once the full body/
    stream is read), so a request logged with no matching response log
    pinpoints the network round-trip itself as the stall point rather than
    something in our own code before or after it.
    """

    async def _log_request(request: httpx.Request) -> None:
        request.extensions[_START_TIME_EXTENSION_KEY] = time.monotonic()
        logger.info("[%s] HTTP request started: %s %s", label, request.method, request.url.path)

    async def _log_response(response: httpx.Response) -> None:
        start = response.request.extensions.get(_START_TIME_EXTENSION_KEY)
        duration = time.monotonic() - start if start is not None else None
        elapsed = f"{duration:.2f}s" if duration is not None else "unknown"
        logger.info(
            "[%s] HTTP response headers received: %s %s status=%s elapsed=%s",
            label,
            response.request.method,
            response.request.url.path,
            response.status_code,
            elapsed,
        )
        # Spec 15.1: llm_requests_total/llm_request_duration_seconds cover
        # actual generation calls only, not the embeddings endpoint (spec's
        # metric list has no separate embeddings metric) — this client is
        # shared by both (get_llm_client vs. get_embedding_client below).
        if label == "gemini-chat":
            metrics.llm_requests_total.labels(
                model=MODEL_NAME, status="success" if response.status_code < 400 else "error"
            ).inc()
            if duration is not None:
                metrics.llm_request_duration_seconds.observe(duration)

    return httpx.AsyncClient(
        timeout=timeout_seconds,
        event_hooks={"request": [_log_request], "response": [_log_response]},
    )


def _require_gemini_key() -> str:
    key = get_settings().gemini_api_key
    if not key:
        raise LLMConfigError("GEMINI_API_KEY is not set")
    return key


# Gemini has no native OpenAI platform key, so it's accessed through its
# OpenAI-compatible endpoint with the Gemini key — never an OpenAI key. An
# explicit timeout bounds how long a turn can hang if the network path to
# Gemini stalls (egress issue, black-holed connection) rather than failing
# fast with an HTTP error — the OpenAI SDK's default timeout is 10 minutes,
# far longer than a chat turn should ever wait.
@lru_cache(maxsize=1)
def get_llm_client() -> AsyncOpenAI:
    """The chat-completions client, built on first use.

    Raises LLMConfigError if GEMINI_API_KEY is not set (never passes
    api_key=None, which would make the openai SDK fall back to
    OPENAI_API_KEY and report a misleading "Missing credentials").
    """
    return AsyncOpenAI(
        api_key=_require_gemini_key(),
        base_url=GEMINI_OPENAI_BASE_URL,
        http_client=build_traced_http_client("gemini-chat", 30.0),
    )


@lru_cache(maxsize=1)
def get_embedding_client() -> AsyncOpenAI:
    """The embeddings client (same Gemini OpenAI-compatible base_url), built
    on first use. 15 s timeout: embed_query() runs inside a 5 s wait_for in
    retrieval, but bounding the client itself guarantees the network call
    unwinds even if cancellation doesn't propagate promptly."""
    return AsyncOpenAI(
        api_key=_require_gemini_key(),
        base_url=GEMINI_OPENAI_BASE_URL,
        http_client=build_traced_http_client("gemini-embed", 15.0),
    )


class LazyChatCompletionsModel(Model):
    """An Agents SDK Model that builds its OpenAIChatCompletionsModel (and
    therefore the LLM client) on the first request, not at import.

    Gemini's compatibility layer only supports Chat Completions, not the
    Responses API — OpenAIChatCompletionsModel is required underneath.
    """

    def __init__(self, model_name: str) -> None:
        self.model_name = model_name
        self._delegate: OpenAIChatCompletionsModel | None = None

    def _get_delegate(self) -> OpenAIChatCompletionsModel:
        if self._delegate is None:
            self._delegate = OpenAIChatCompletionsModel(model=self.model_name, openai_client=get_llm_client())
        return self._delegate

    async def get_response(
        self,
        system_instructions: str | None,
        input: str | list[TResponseInputItem],
        model_settings: ModelSettings,
        tools: list[Tool],
        output_schema: AgentOutputSchemaBase | None,
        handoffs: list[Handoff],
        tracing: ModelTracing,
        *,
        previous_response_id: str | None,
        conversation_id: str | None,
        prompt: ResponsePromptParam | None,
    ) -> ModelResponse:
        return await self._get_delegate().get_response(
            system_instructions,
            input,
            model_settings,
            tools,
            output_schema,
            handoffs,
            tracing,
            previous_response_id=previous_response_id,
            conversation_id=conversation_id,
            prompt=prompt,
        )

    def stream_response(
        self,
        system_instructions: str | None,
        input: str | list[TResponseInputItem],
        model_settings: ModelSettings,
        tools: list[Tool],
        output_schema: AgentOutputSchemaBase | None,
        handoffs: list[Handoff],
        tracing: ModelTracing,
        *,
        previous_response_id: str | None,
        conversation_id: str | None,
        prompt: ResponsePromptParam | None,
    ) -> AsyncIterator[TResponseStreamEvent]:
        return self._get_delegate().stream_response(
            system_instructions,
            input,
            model_settings,
            tools,
            output_schema,
            handoffs,
            tracing,
            previous_response_id=previous_response_id,
            conversation_id=conversation_id,
            prompt=prompt,
        )

    def get_retry_advice(self, request: ModelRetryAdviceRequest) -> ModelRetryAdvice | None:
        if self._delegate is None:
            return None
        return self._delegate.get_retry_advice(request)


# The ONLY model object agents use (CLAUDE.md §5 rule 3).
chat_model = LazyChatCompletionsModel(MODEL_NAME)


# Gemini's OpenAI-compatible endpoint intermittently returns transient 5xx
# ("high demand") errors and connection drops. The Agents SDK's runner-managed
# retry is opt-in (agents/run_internal/model_retry.py returns retry=False
# whenever no policy is configured) — without this, a single transient
# failure surfaces straight to the customer as a generic error. This is
# applied via RunConfig at every Runner.run/run_streamed call site
# (backend/guardrails/runner.py) rather than per-agent, so it's defined once
# and covers every agent uniformly.
_RETRY_POLICY = retry_policies.any(
    retry_policies.provider_suggested(),
    retry_policies.network_error(),
    retry_policies.http_status([408, 429, 500, 502, 503, 504]),
)

DEFAULT_MODEL_SETTINGS = ModelSettings(
    retry=ModelRetrySettings(max_retries=3, policy=_RETRY_POLICY),
)

DEFAULT_RUN_CONFIG = RunConfig(model_settings=DEFAULT_MODEL_SETTINGS)


# ---------------------------------------------------------------------------
# Circuit breaker (spec 6.1.1)
# ---------------------------------------------------------------------------
#
# Sits above the per-call retry policy above: that policy handles a single
# turn's transient failures (a 503 mid-turn gets retried within the same
# turn), but says nothing about a *sustained* Gemini outage — every turn
# during it would still attempt the full retry sequence, each one taking as
# long as the retries do to fail, and hammering an already-struggling
# endpoint. The circuit breaker tracks failures across turns/process-wide and
# fails fast without calling the LLM at all once genuinely open, exactly the
# gap spec 6.1.1 describes.
CIRCUIT_FAILURE_THRESHOLD = 5
CIRCUIT_FAILURE_WINDOW_SECONDS = 60
CIRCUIT_OPEN_DURATION_SECONDS = 30

DEGRADED_MESSAGE = (
    "I'm experiencing temporary difficulties. Please try again in a few moments, "
    "or I can connect you with a support agent."
)

_failure_timestamps: list[float] = []
_circuit_opened_at: float | None = None


def record_llm_success() -> None:
    """Call after any turn that completed without an unhandled provider
    failure — clears the failure count, closing the circuit if it was
    half-open."""
    global _circuit_opened_at
    _failure_timestamps.clear()
    _circuit_opened_at = None


def record_llm_failure() -> None:
    """Call after a turn's LLM call failed even after the retry policy above
    exhausted its attempts. Opens the circuit once CIRCUIT_FAILURE_THRESHOLD
    failures land within CIRCUIT_FAILURE_WINDOW_SECONDS of each other."""
    global _circuit_opened_at
    now = time.monotonic()
    _failure_timestamps.append(now)
    while _failure_timestamps and now - _failure_timestamps[0] > CIRCUIT_FAILURE_WINDOW_SECONDS:
        _failure_timestamps.pop(0)
    if len(_failure_timestamps) >= CIRCUIT_FAILURE_THRESHOLD:
        _circuit_opened_at = now
        logger.warning(
            "Circuit breaker OPEN: %d LLM failures within %ds", len(_failure_timestamps), CIRCUIT_FAILURE_WINDOW_SECONDS
        )


def is_circuit_open() -> bool:
    """False during the "half-open" probe window (spec 6.1.1: one call is
    let through 30s after opening to test recovery) — the very next
    record_llm_success()/record_llm_failure() then closes or re-opens it."""
    if _circuit_opened_at is None:
        return False
    return time.monotonic() - _circuit_opened_at < CIRCUIT_OPEN_DURATION_SECONDS
