"""LLM/embedding client wiring.

No network client is built at import time (CLAUDE.md G17): importing any
backend module must work with GEMINI_API_KEY unset (CI has no secrets). The
clients are created lazily, on first real use, by the cached factories
get_llm_client() / get_embedding_client(); a missing key raises
LLMConfigError only then. Agents get the one model object, `chat_model`, a
FallbackChatModel whose per-provider models are also built on first use.
"""

from __future__ import annotations

import logging
import time
from functools import lru_cache

import httpx
from agents import AsyncOpenAI, RunConfig, set_tracing_disabled

from backend.config import get_settings
from backend.llm.fallback_model import FallbackChatModel
from backend.observability import metrics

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
        # (llm_requests_total is counted per provider by FallbackChatModel.)
        if label.startswith("llm-") and duration is not None:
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


def _embedding_client(api_key: str) -> AsyncOpenAI:
    return AsyncOpenAI(
        api_key=api_key,
        base_url=GEMINI_OPENAI_BASE_URL,
        http_client=build_traced_http_client("gemini-embed", 15.0),
    )


@lru_cache(maxsize=1)
def get_embedding_fallback_client() -> AsyncOpenAI | None:
    """Same embedding model on EMBEDDING_FALLBACK_API_KEY (spec 6.1.1), or
    None when no fallback key is configured."""
    key = get_settings().embedding_fallback_api_key
    return _embedding_client(key) if key else None


@lru_cache(maxsize=1)
def get_embedding_client() -> AsyncOpenAI:
    """The primary embeddings client (EMBEDDING_API_KEY, else the provider-#1
    / GEMINI_API_KEY key), built on first use. 15 s timeout bounds the
    network call even if a caller's cancellation doesn't propagate."""
    key = get_settings().primary_embedding_api_key
    if not key:
        raise LLMConfigError("GEMINI_API_KEY is not set")
    return _embedding_client(key)


# The ONLY model object agents use (CLAUDE.md §5 rule 3): the fallback chain
# over LLM_1..5 providers (spec 6.1.1), each an OpenAIChatCompletionsModel
# built on first use.
chat_model = FallbackChatModel()

# No runner-level retry policy: FallbackChatModel owns retries (one quick
# retry on timeout/5xx, then the next provider), and SDK-level retries would
# multiply calls against an already-failing chain.
DEFAULT_RUN_CONFIG = RunConfig()


# Spec 6.1.1: shown (in the customer's language) only when every provider in
# the chain is unavailable. Per-provider health replaced v1's global circuit
# breaker (backend/llm/provider_health.py).
DEGRADED_MESSAGE = (
    "I'm experiencing temporary difficulties. Please try again in a few moments, "
    "or I can connect you with a support agent."
)
# Fixed translations (no LLM is available when this is shown). Pending the
# native-speaker review in chunk 27.4.
DEGRADED_MESSAGES: dict[str, str] = {
    "en": DEGRADED_MESSAGE,
    "es": "Estoy teniendo dificultades temporales. Inténtalo de nuevo en unos momentos, "
    "o puedo ponerte en contacto con un agente de soporte.",
    "fr": "Je rencontre des difficultés temporaires. Veuillez réessayer dans quelques instants, "
    "ou je peux vous mettre en relation avec un agent du support.",
    "ar": "أواجه صعوبات مؤقتة. يرجى المحاولة مرة أخرى بعد لحظات، أو يمكنني توصيلك بأحد موظفي الدعم.",
    "ur": "مجھے عارضی مشکلات کا سامنا ہے۔ براہِ کرم کچھ دیر بعد دوبارہ کوشش کریں، "
    "یا میں آپ کو سپورٹ ٹیم سے رابطہ کروا سکتا ہوں۔",
    "hi": "मुझे अस्थायी कठिनाइयों का सामना करना पड़ रहा है। कृपया कुछ क्षणों में फिर से प्रयास करें, "
    "या मैं आपको सहायता एजेंट से जोड़ सकता हूँ।",
}


def degraded_message_for(customer_text: str) -> str:
    """The degraded message in the language the customer wrote in (spec
    6.1.1), English when the language is unknown or unsupported."""
    from backend.guardrails.security import detect_language

    return DEGRADED_MESSAGES.get(detect_language(customer_text) or "en", DEGRADED_MESSAGE)
