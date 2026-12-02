"""Per-provider health state and proactive budgets (spec 6.1.1).

Each provider in the chain is `ok`, `cooling` (rate-limited / out of quota
until a time) or `open` (circuit open: repeated failures or a bad key).
State lives in Redis so every process shares it, with an in-memory
fallback when Redis errors. Rules:

- 429 quota / daily limit   → cooling until Retry-After / X-RateLimit-Reset,
                              else 1 h for daily quotas (re-probed hourly),
                              else 15 min
- 429 short-term rate limit → cooling for Retry-After (default 20 s)
- 5xx / timeout / connection → breaker: 5 failures in 60 s → open 30 s, then
                              exactly one half-open probe
- 401 / 403                 → open 1 h, ERROR log, team alert
- 404 model not found       → open 1 h + alert (OpenRouter `:free` rotation, G12)
- 400                       → skip this provider for this call only

Proactive budgets: optional RPM / RPD per provider; a provider over budget
is skipped before it would return 429.

This replaces v1's single global circuit breaker.
"""

import asyncio
import json
import logging
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

import httpx
import openai
from redis.exceptions import RedisError

from backend.config import get_settings
from backend.llm.provider_config import ProviderConfig
from backend.services.redis_client import get_redis_client

logger = logging.getLogger(__name__)
settings = get_settings()

_KEY_PREFIX = f"{settings.tenant_id}:llm:"
_REDIS_UNAVAILABLE_ERRORS = (RedisError, OSError, asyncio.TimeoutError)

QUOTA_COOLDOWN_SECONDS = 15 * 60
DAILY_QUOTA_COOLDOWN_SECONDS = 60 * 60
RATE_LIMIT_COOLDOWN_SECONDS = 20
BREAKER_FAILURE_THRESHOLD = 5
BREAKER_WINDOW_SECONDS = 60
BREAKER_OPEN_SECONDS = 30
AUTH_OPEN_SECONDS = 60 * 60
NOT_FOUND_OPEN_SECONDS = 60 * 60
# A half-open probe that never reports back frees the slot after this long.
HALF_OPEN_PROBE_TIMEOUT_SECONDS = 30
STATE_TTL_SECONDS = 2 * 24 * 60 * 60

_QUOTA_MARKERS = ("quota", "resource_exhausted", "exceeded your current", "insufficient_quota", "billing")
_DAILY_MARKERS = ("per day", "perday", "daily", "requests per day", "rpd")

# Injectable wall clock (shared across processes through Redis).
_now = time.time


class HealthState(StrEnum):
    OK = "ok"
    COOLING = "cooling"
    OPEN = "open"


class FailureKind(StrEnum):
    QUOTA = "quota_429"
    RATE_LIMIT = "rate_limit_429"
    TRANSIENT = "transient"
    AUTH = "auth"
    NOT_FOUND = "model_not_found"
    BAD_REQUEST = "bad_request"


@dataclass
class ProviderHealth:
    state: HealthState = HealthState.OK
    until: float = 0.0
    reason: str = ""
    failures: list[float] = field(default_factory=list)
    probe_started_at: float = 0.0

    def to_json(self) -> str:
        return json.dumps({**asdict(self), "state": self.state.value})

    @classmethod
    def from_json(cls, raw: str) -> "ProviderHealth":
        data: dict[str, Any] = json.loads(raw)
        return cls(
            state=HealthState(data.get("state", "ok")),
            until=float(data.get("until", 0.0)),
            reason=str(data.get("reason", "")),
            failures=[float(t) for t in data.get("failures", [])],
            probe_started_at=float(data.get("probe_started_at", 0.0)),
        )


@dataclass(frozen=True)
class FailureOutcome:
    kind: FailureKind
    state: HealthState
    alert: bool  # the team should be alerted (401/403, model gone)


# --- storage (Redis, in-memory fallback) --------------------------------------

_memory_state: dict[str, str] = {}
_memory_counters: dict[str, tuple[int, float]] = {}


def reset_memory_state() -> None:
    """Clear the in-memory fallback (tests)."""
    _memory_state.clear()
    _memory_counters.clear()


def _state_key(provider: ProviderConfig) -> str:
    return f"{_KEY_PREFIX}health:{provider.index}:{provider.name}"


async def _load(provider: ProviderConfig) -> ProviderHealth:
    key = _state_key(provider)
    raw: str | None
    try:
        value = await get_redis_client().get(key)
        raw = value.decode() if isinstance(value, bytes) else value
    except _REDIS_UNAVAILABLE_ERRORS as exc:
        logger.warning("llm_health_redis_unavailable: using in-memory state (%s)", type(exc).__name__)
        raw = _memory_state.get(key)
    return ProviderHealth.from_json(raw) if raw else ProviderHealth()


async def _save(provider: ProviderConfig, health: ProviderHealth) -> None:
    key = _state_key(provider)
    raw = health.to_json()
    _memory_state[key] = raw
    try:
        await get_redis_client().set(key, raw, ex=STATE_TTL_SECONDS)
    except _REDIS_UNAVAILABLE_ERRORS as exc:
        logger.warning("llm_health_redis_unavailable: state kept in memory (%s)", type(exc).__name__)


async def _incr(key: str, window_seconds: int) -> int:
    try:
        client = get_redis_client()
        count = await client.incr(key)
        if count == 1:
            await client.expire(key, window_seconds)
        return int(count)
    except _REDIS_UNAVAILABLE_ERRORS as exc:
        logger.warning("llm_budget_redis_unavailable: counting in memory (%s)", type(exc).__name__)
        count, expires_at = _memory_counters.get(key, (0, 0.0))
        if _now() >= expires_at:
            count, expires_at = 0, _now() + window_seconds
        _memory_counters[key] = (count + 1, expires_at)
        return count + 1


# --- classification -------------------------------------------------------------


def _header_seconds(headers: httpx.Headers | None, now: float) -> float | None:
    """Seconds from Retry-After (seconds or HTTP date) or X-RateLimit-Reset
    (epoch seconds/ms, or relative seconds)."""
    if headers is None:
        return None
    retry_after = headers.get("retry-after")
    if retry_after:
        try:
            return max(float(retry_after), 0.0)
        except ValueError:
            try:
                from email.utils import parsedate_to_datetime

                return max(parsedate_to_datetime(retry_after).timestamp() - now, 0.0)
            except (TypeError, ValueError):
                pass
    reset = headers.get("x-ratelimit-reset") or headers.get("x-ratelimit-reset-requests")
    if reset:
        try:
            value = float(reset.rstrip("s"))
        except ValueError:
            return None
        if value > 1e12:  # epoch milliseconds
            value /= 1000
        return max(value - now, 0.0) if value > 1e9 else max(value, 0.0)
    return None


def _error_text(exc: BaseException) -> str:
    parts = [str(exc)]
    body = getattr(exc, "body", None)
    if body is not None:
        parts.append(json.dumps(body) if not isinstance(body, str) else body)
    return " ".join(parts).lower()


def classify_error(exc: BaseException) -> FailureKind:
    if isinstance(exc, openai.APIStatusError):
        status = exc.status_code
        if status == 429:
            return FailureKind.QUOTA if any(m in _error_text(exc) for m in _QUOTA_MARKERS) else FailureKind.RATE_LIMIT
        if status in (401, 403):
            return FailureKind.AUTH
        if status == 404:
            return FailureKind.NOT_FOUND
        if status in (400, 413, 422):
            return FailureKind.BAD_REQUEST
        return FailureKind.TRANSIENT
    return FailureKind.TRANSIENT  # timeouts, connection errors, anything unexpected


# --- public API ------------------------------------------------------------------


async def get_health(provider: ProviderConfig) -> ProviderHealth:
    return await _load(provider)


async def is_healthy_now(provider: ProviderConfig) -> bool:
    """Read-only: ok, or its cooling/open period has expired (for /health;
    unlike is_available it never claims the half-open probe)."""
    health = await _load(provider)
    return health.state == HealthState.OK or _now() >= health.until


async def is_available(provider: ProviderConfig) -> bool:
    """True if a call may go to this provider now. An expired cooling period
    returns to ok; an expired open circuit lets exactly one half-open probe
    through (the caller that gets True), others keep skipping it."""
    health = await _load(provider)
    now = _now()
    if health.state == HealthState.OK:
        return True
    if now < health.until:
        return False
    if health.state == HealthState.COOLING:
        return True
    # OPEN and expired: half-open probe, one at a time.
    if health.probe_started_at and now - health.probe_started_at < HALF_OPEN_PROBE_TIMEOUT_SECONDS:
        return False
    health.probe_started_at = now
    await _save(provider, health)
    return True


async def try_consume_budget(provider: ProviderConfig) -> bool:
    """Count one request against RPM/RPD. False (skip the provider) if the
    request would exceed either budget."""
    now = _now()
    if provider.rpm is not None:
        minute = int(now // 60)
        if await _incr(f"{_KEY_PREFIX}budget:{provider.index}:rpm:{minute}", 60) > provider.rpm:
            return False
    if provider.rpd is not None:
        day = datetime.fromtimestamp(now, tz=UTC).strftime("%Y%m%d")
        if await _incr(f"{_KEY_PREFIX}budget:{provider.index}:rpd:{day}", 24 * 60 * 60) > provider.rpd:
            return False
    return True


async def record_success(provider: ProviderConfig) -> None:
    health = await _load(provider)
    if health.state != HealthState.OK or health.failures or health.probe_started_at:
        await _save(provider, ProviderHealth())


async def record_failure(provider: ProviderConfig, exc: BaseException) -> FailureOutcome:
    """Apply the classification rules. Returns what happened, including
    whether the team should be alerted."""
    kind = classify_error(exc)
    now = _now()
    headers = exc.response.headers if isinstance(exc, openai.APIStatusError) else None

    if kind == FailureKind.BAD_REQUEST:
        logger.info("llm_provider_bad_request: skipping %s for this call only", provider.name)
        return FailureOutcome(kind, (await _load(provider)).state, alert=False)

    health = await _load(provider)
    alert = False
    if kind == FailureKind.QUOTA:
        default = DAILY_QUOTA_COOLDOWN_SECONDS if any(m in _error_text(exc) for m in _DAILY_MARKERS) else None
        wait = _header_seconds(headers, now)
        health = ProviderHealth(HealthState.COOLING, now + (wait or default or QUOTA_COOLDOWN_SECONDS), kind.value)
    elif kind == FailureKind.RATE_LIMIT:
        wait = _header_seconds(headers, now)
        health = ProviderHealth(HealthState.COOLING, now + (wait or RATE_LIMIT_COOLDOWN_SECONDS), kind.value)
    elif kind == FailureKind.AUTH:
        health = ProviderHealth(HealthState.OPEN, now + AUTH_OPEN_SECONDS, kind.value)
        alert = True
        logger.error("llm_provider_auth_failed: provider %s rejected its API key; open for 1 h", provider.name)
    elif kind == FailureKind.NOT_FOUND:
        health = ProviderHealth(HealthState.OPEN, now + NOT_FOUND_OPEN_SECONDS, kind.value)
        alert = True
        logger.error("llm_provider_model_not_found: provider %s model unavailable; open for 1 h", provider.name)
    else:
        if health.state == HealthState.OPEN and health.probe_started_at:
            # The half-open probe failed: open again.
            health = ProviderHealth(HealthState.OPEN, now + BREAKER_OPEN_SECONDS, "breaker_probe_failed")
        else:
            failures = [t for t in health.failures if now - t < BREAKER_WINDOW_SECONDS] + [now]
            if len(failures) >= BREAKER_FAILURE_THRESHOLD:
                health = ProviderHealth(HealthState.OPEN, now + BREAKER_OPEN_SECONDS, "breaker_open")
                logger.warning("llm_provider_breaker_open: %s (%d failures in 60 s)", provider.name, len(failures))
            else:
                health.failures = failures
    await _save(provider, health)
    logger.warning("llm_provider_failure: %s kind=%s state=%s", provider.name, kind.value, health.state.value)
    return FailureOutcome(kind, health.state, alert)
