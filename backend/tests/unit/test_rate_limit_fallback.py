"""Spec 13 Redis-down fallback (chunk 19.6): with Redis forced down, an
in-memory per-process sliding window still rejects over-limit traffic and a
WARNING is logged."""

import logging

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from backend.services import rate_limit_service


class _DownRedis:
    """Every command fails the way an unreachable Redis does."""

    def __getattr__(self, _name: str):
        async def _fail(*_args, **_kwargs):
            raise RedisConnectionError("Error -2 connecting to redis. Name or service not known.")

        return _fail


class _FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def redis_down(monkeypatch: pytest.MonkeyPatch) -> _FakeClock:
    clock = _FakeClock()
    monkeypatch.setattr(rate_limit_service, "get_redis_client", lambda: _DownRedis())
    monkeypatch.setattr(rate_limit_service, "_now", clock)
    monkeypatch.setattr(rate_limit_service.settings, "rate_limit_enabled", True)
    rate_limit_service.reset_memory_fallback()
    yield clock
    rate_limit_service.reset_memory_fallback()


@pytest.mark.asyncio
async def test_rejects_over_limit_when_redis_is_down(redis_down: _FakeClock, caplog: pytest.LogCaptureFixture):
    with caplog.at_level(logging.WARNING, logger="backend.services.rate_limit_service"):
        results = [await rate_limit_service.check_and_increment("k", limit=3) for _ in range(5)]
    assert results == [True, True, True, False, False]
    assert any("rate_limit_redis_unavailable" in r.getMessage() for r in caplog.records)
    assert all(r.levelno == logging.WARNING for r in caplog.records if "rate_limit" in r.getMessage())


@pytest.mark.asyncio
async def test_sliding_window_frees_capacity_as_old_calls_age_out(redis_down: _FakeClock):
    assert await rate_limit_service.check_and_increment("k", limit=2, window_seconds=60)
    redis_down.now += 30
    assert await rate_limit_service.check_and_increment("k", limit=2, window_seconds=60)
    assert not await rate_limit_service.check_and_increment("k", limit=2, window_seconds=60)
    redis_down.now += 31  # the first call is now older than 60 s
    assert await rate_limit_service.check_and_increment("k", limit=2, window_seconds=60)
    assert not await rate_limit_service.check_and_increment("k", limit=2, window_seconds=60)


@pytest.mark.asyncio
async def test_keys_are_isolated_in_memory(redis_down: _FakeClock):
    assert await rate_limit_service.check_and_increment("a", limit=1)
    assert not await rate_limit_service.check_and_increment("a", limit=1)
    assert await rate_limit_service.check_and_increment("b", limit=1)


@pytest.mark.asyncio
async def test_session_limit_enforced_with_retry_after_when_redis_down(
    redis_down: _FakeClock, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(rate_limit_service.settings, "rate_limit_per_session_per_minute", 2)
    monkeypatch.setattr(rate_limit_service.settings, "rate_limit_per_session_per_hour", 1000)
    monkeypatch.setattr(rate_limit_service.settings, "rate_limit_per_ip_per_minute", 1000)
    monkeypatch.setattr(rate_limit_service.settings, "rate_limit_llm_calls_per_minute_global", 1000)

    assert (await rate_limit_service.check_session_and_ip("s1", "1.2.3.4"))[0]
    redis_down.now += 10
    assert (await rate_limit_service.check_session_and_ip("s1", "1.2.3.4"))[0]
    allowed, reason, retry_after = await rate_limit_service.check_session_and_ip("s1", "1.2.3.4")
    assert (allowed, reason) == (False, "session")
    assert 1 <= retry_after <= 51


@pytest.mark.asyncio
async def test_ip_and_global_limits_enforced_when_redis_down(redis_down: _FakeClock, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(rate_limit_service.settings, "rate_limit_per_session_per_minute", 1000)
    monkeypatch.setattr(rate_limit_service.settings, "rate_limit_per_session_per_hour", 1000)
    monkeypatch.setattr(rate_limit_service.settings, "rate_limit_per_ip_per_minute", 1)
    monkeypatch.setattr(rate_limit_service.settings, "rate_limit_llm_calls_per_minute_global", 2)

    assert (await rate_limit_service.check_session_and_ip("s1", "9.9.9.9"))[0]
    assert (await rate_limit_service.check_session_and_ip("s2", "9.9.9.9"))[1] == "ip"
    assert (await rate_limit_service.check_session_and_ip("s3", "8.8.8.8"))[0]
    assert (await rate_limit_service.check_session_and_ip("s4", "7.7.7.7"))[1] == "llm_global"


@pytest.mark.asyncio
async def test_websocket_connection_cap_enforced_when_redis_down(
    redis_down: _FakeClock, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(rate_limit_service.settings, "rate_limit_ws_connections_per_ip", 2)
    ip = "5.5.5.5"
    assert await rate_limit_service.register_websocket_connection(ip)
    assert await rate_limit_service.register_websocket_connection(ip)
    assert not await rate_limit_service.register_websocket_connection(ip)
    await rate_limit_service.release_websocket_connection(ip)
    assert await rate_limit_service.register_websocket_connection(ip)


@pytest.mark.asyncio
async def test_release_when_redis_down_and_nothing_counted_in_memory_does_not_raise(redis_down: _FakeClock):
    await rate_limit_service.release_websocket_connection("6.6.6.6")
