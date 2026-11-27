"""Rate limiting (Phase 8, spec 13). Protects LLM quota, Qdrant, the
database, and server resources from a single abusive session or IP —
enforced in backend.websocket.handler on every inbound user_message.

Primary store: Redis fixed windows (one INCR + a conditional EXPIRE per
check), shared by every process. Spec 13 Redis-down fallback: when a Redis
call errors, an in-memory per-process sliding window takes over for that
check and a WARNING is logged. It is approximate (per process, not shared),
but over-limit traffic is still rejected instead of let through unchecked.
"""

import asyncio
import logging
import time
from collections import deque

from redis.exceptions import RedisError

from backend.config import get_settings
from backend.services.redis_client import get_redis_client

settings = get_settings()
logger = logging.getLogger(__name__)

# Phase 17 (spec 20.3): all Redis keys prefixed with {tenant_id}: so a
# shared Redis instance can't cross-contaminate rate-limit counters between
# tenants. The in-memory fallback uses the same prefixed keys.
_KEY_PREFIX = f"{settings.tenant_id}:ratelimit:"

# Errors that mean "Redis is unavailable" (connection refused, timeouts,
# DNS failure) as opposed to a programming error.
_REDIS_UNAVAILABLE_ERRORS = (RedisError, OSError, asyncio.TimeoutError)

# Injectable clock for the in-memory fallback (tests use a fake clock).
_now = time.monotonic

# key -> timestamps of counted calls within the key's window.
_memory_windows: dict[str, deque[float]] = {}
# ip key -> concurrent WebSocket connections counted while Redis was down.
_memory_ws_connections: dict[str, int] = {}


def _warn_fallback(operation: str, exc: BaseException) -> None:
    logger.warning("rate_limit_redis_unavailable: using in-memory fallback for %s (%s)", operation, type(exc).__name__)


def _memory_check(redis_key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
    """Sliding window over the last `window_seconds`. Counts the call only
    when allowed. Returns (allowed, retry_after_seconds)."""
    now = _now()
    window = _memory_windows.setdefault(redis_key, deque())
    while window and now - window[0] >= window_seconds:
        window.popleft()
    if len(window) < limit:
        window.append(now)
        return True, 0
    retry_after = int(window[0] + window_seconds - now) + 1
    return False, max(retry_after, 1)


def reset_memory_fallback() -> None:
    """Clear the in-memory fallback state (tests)."""
    _memory_windows.clear()
    _memory_ws_connections.clear()


async def _check(key: str, limit: int, window_seconds: int = 60) -> tuple[bool, int]:
    """(allowed, retry_after_seconds) for one call against `key`."""
    redis_key = f"{_KEY_PREFIX}{key}"
    try:
        client = get_redis_client()
        count = await client.incr(redis_key)
        if count == 1:
            await client.expire(redis_key, window_seconds)
        if count <= limit:
            return True, 0
        ttl = await client.ttl(redis_key)
        return False, ttl if ttl and ttl > 0 else 1
    except _REDIS_UNAVAILABLE_ERRORS as exc:
        _warn_fallback(f"key={key}", exc)
        return _memory_check(redis_key, limit, window_seconds)


async def check_and_increment(key: str, limit: int, window_seconds: int = 60) -> bool:
    """Returns True if this call is within the limit (and counts it towards
    the window), False if the caller has exceeded `limit` calls within the
    current `window_seconds` window.
    """
    allowed, _ = await _check(key, limit, window_seconds)
    return allowed


async def check_session_and_ip(session_id: str, client_ip: str | None) -> tuple[bool, str | None, int]:
    """Checks the per-session (1min + 1hr), per-IP (1min), and global LLM
    (1min) limits (spec 13.1). Returns (allowed, reason, retry_after_seconds)
    — reason is "session"/"ip"/"llm_global" when rejected, so the caller can
    log which limit tripped without exposing that detail to the customer.
    spec 20.1's RATE_LIMIT_ENABLED short-circuits this entirely when False.
    """
    if not settings.rate_limit_enabled:
        return True, None, 0

    checks: list[tuple[str, str, int, int]] = [
        ("session", f"session:{session_id}", settings.rate_limit_per_session_per_minute, 60),
        ("session", f"session_hour:{session_id}", settings.rate_limit_per_session_per_hour, 3600),
    ]
    if client_ip:
        checks.append(("ip", f"ip:{client_ip}", settings.rate_limit_per_ip_per_minute, 60))
    checks.append(("llm_global", "llm_global", settings.rate_limit_llm_calls_per_minute_global, 60))

    for reason, key, limit, window_seconds in checks:
        allowed, retry_after = await _check(key, limit, window_seconds)
        if not allowed:
            return False, reason, retry_after
    return True, None, 0


async def register_websocket_connection(client_ip: str) -> bool:
    """Spec 13.1: max `rate_limit_ws_connections_per_ip` concurrent WebSocket
    connections per IP. Returns False (caller must refuse the upgrade)
    without incrementing if already at the limit — pairs with
    release_websocket_connection(), which must be called exactly once per
    successful True return, even on abnormal disconnect."""
    if not settings.rate_limit_enabled:
        return True
    redis_key = f"{_KEY_PREFIX}ws_connections:{client_ip}"
    try:
        client = get_redis_client()
        count = await client.incr(redis_key)
        await client.expire(redis_key, 3600)  # safety net against a leaked counter if release is ever missed
        if count > settings.rate_limit_ws_connections_per_ip:
            await client.decr(redis_key)
            return False
        return True
    except _REDIS_UNAVAILABLE_ERRORS as exc:
        _warn_fallback("ws_connections", exc)
        current = _memory_ws_connections.get(redis_key, 0)
        if current >= settings.rate_limit_ws_connections_per_ip:
            return False
        _memory_ws_connections[redis_key] = current + 1
        return True


async def release_websocket_connection(client_ip: str) -> None:
    redis_key = f"{_KEY_PREFIX}ws_connections:{client_ip}"
    if _memory_ws_connections.get(redis_key, 0) > 0:
        # Counted in memory while Redis was down: release it there.
        _memory_ws_connections[redis_key] -= 1
        if _memory_ws_connections[redis_key] <= 0:
            del _memory_ws_connections[redis_key]
        return
    try:
        client = get_redis_client()
        new_count = await client.decr(redis_key)
        if new_count <= 0:
            await client.delete(redis_key)
    except _REDIS_UNAVAILABLE_ERRORS as exc:
        _warn_fallback("ws_connections_release", exc)
