"""Chunk 19.10: every provider-health rule with a fake clock (spec 6.1.1),
against a fake shared Redis and with Redis down (in-memory fallback)."""

import logging

import httpx
import openai
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from backend.llm import provider_health as ph
from backend.llm.provider_config import ProviderConfig
from backend.llm.provider_health import FailureKind, HealthState


class FakeRedis:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.counters: dict[str, int] = {}

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.data[key] = value

    async def incr(self, key: str) -> int:
        self.counters[key] = self.counters.get(key, 0) + 1
        return self.counters[key]

    async def expire(self, key: str, seconds: int) -> None:
        return None


class DownRedis:
    def __getattr__(self, _name: str):
        async def _fail(*_a, **_k):
            raise RedisConnectionError("redis down")

        return _fail


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture(params=["redis", "redis_down"])
def env(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    client = FakeRedis() if request.param == "redis" else DownRedis()
    monkeypatch.setattr(ph, "get_redis_client", lambda: client)
    monkeypatch.setattr(ph, "_now", clock)
    ph.reset_memory_state()
    yield clock
    ph.reset_memory_state()


def provider(index: int = 1, **kw) -> ProviderConfig:
    defaults = {"name": f"p{index}", "base_url": "https://x", "api_key": "k", "model": "m", "tier": "free"}
    return ProviderConfig(index=index, **{**defaults, **kw})


def status_error(status: int, message: str = "error", headers: dict | None = None, body: object = None):
    request = httpx.Request("POST", "https://x/chat/completions")
    response = httpx.Response(status, headers=headers or {}, request=request)
    return openai.APIStatusError(message, response=response, body=body)


def timeout_error() -> openai.APITimeoutError:
    return openai.APITimeoutError(request=httpx.Request("POST", "https://x"))


# --- classification ----------------------------------------------------------


@pytest.mark.parametrize(
    "exc,kind",
    [
        (status_error(429, "You exceeded your current quota"), FailureKind.QUOTA),
        (status_error(429, "x", body={"error": {"status": "RESOURCE_EXHAUSTED"}}), FailureKind.QUOTA),
        (status_error(429, "Too many requests, slow down"), FailureKind.RATE_LIMIT),
        (status_error(500), FailureKind.TRANSIENT),
        (status_error(503, "high demand"), FailureKind.TRANSIENT),
        (timeout_error(), FailureKind.TRANSIENT),
        (openai.APIConnectionError(request=httpx.Request("POST", "https://x")), FailureKind.TRANSIENT),
        (status_error(401), FailureKind.AUTH),
        (status_error(403), FailureKind.AUTH),
        (status_error(404, "model not found"), FailureKind.NOT_FOUND),
        (status_error(400, "tool schema rejected"), FailureKind.BAD_REQUEST),
    ],
)
def test_classification(exc: BaseException, kind: FailureKind) -> None:
    assert ph.classify_error(exc) == kind


# --- rules ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_quota_429_without_headers_cools_for_15_minutes(env: Clock) -> None:
    p = provider()
    outcome = await ph.record_failure(p, status_error(429, "exceeded your current quota"))
    assert (outcome.kind, outcome.state, outcome.alert) == (FailureKind.QUOTA, HealthState.COOLING, False)
    env.now += 15 * 60 - 1
    assert not await ph.is_available(p)
    env.now += 2
    assert await ph.is_available(p)


@pytest.mark.asyncio
async def test_daily_quota_429_cools_for_an_hour_then_reprobes(env: Clock) -> None:
    p = provider()
    await ph.record_failure(p, status_error(429, "Quota exceeded: generate content requests per day limit"))
    env.now += 59 * 60
    assert not await ph.is_available(p)
    env.now += 61
    assert await ph.is_available(p)


@pytest.mark.asyncio
async def test_quota_429_honours_retry_after(env: Clock) -> None:
    p = provider()
    await ph.record_failure(p, status_error(429, "quota exceeded", headers={"retry-after": "120"}))
    env.now += 119
    assert not await ph.is_available(p)
    env.now += 2
    assert await ph.is_available(p)


@pytest.mark.asyncio
async def test_quota_429_honours_x_ratelimit_reset_epoch(env: Clock) -> None:
    p = provider()
    reset_at = str(int(env.now + 300))
    await ph.record_failure(p, status_error(429, "quota", headers={"x-ratelimit-reset": reset_at}))
    env.now += 299
    assert not await ph.is_available(p)
    env.now += 2
    assert await ph.is_available(p)


@pytest.mark.asyncio
async def test_short_429_cools_for_retry_after_default_20s(env: Clock) -> None:
    p = provider()
    outcome = await ph.record_failure(p, status_error(429, "rate limited"))
    assert outcome.state == HealthState.COOLING
    env.now += 19
    assert not await ph.is_available(p)
    env.now += 2
    assert await ph.is_available(p)

    q = provider(2)
    await ph.record_failure(q, status_error(429, "rate limited", headers={"retry-after": "5"}))
    env.now += 6
    assert await ph.is_available(q)


@pytest.mark.asyncio
async def test_breaker_opens_after_5_transient_failures_in_60s(env: Clock) -> None:
    p = provider()
    for _ in range(4):
        outcome = await ph.record_failure(p, status_error(503))
        assert outcome.state == HealthState.OK
        env.now += 10
    outcome = await ph.record_failure(p, timeout_error())
    assert outcome.state == HealthState.OPEN
    assert not await ph.is_available(p)


@pytest.mark.asyncio
async def test_failures_spread_beyond_60s_do_not_open_the_breaker(env: Clock) -> None:
    p = provider()
    for _ in range(6):
        outcome = await ph.record_failure(p, status_error(500))
        env.now += 20
    assert outcome.state == HealthState.OK
    assert await ph.is_available(p)


@pytest.mark.asyncio
async def test_open_breaker_allows_one_half_open_probe_after_30s(env: Clock) -> None:
    p = provider()
    for _ in range(5):
        await ph.record_failure(p, status_error(502))
    env.now += 29
    assert not await ph.is_available(p)
    env.now += 2
    assert await ph.is_available(p)  # the probe
    assert not await ph.is_available(p)  # everyone else keeps skipping
    await ph.record_success(p)
    assert await ph.is_available(p)
    assert (await ph.get_health(p)).state == HealthState.OK


@pytest.mark.asyncio
async def test_failed_half_open_probe_reopens_for_30s(env: Clock) -> None:
    p = provider()
    for _ in range(5):
        await ph.record_failure(p, status_error(500))
    env.now += 31
    assert await ph.is_available(p)
    outcome = await ph.record_failure(p, status_error(500))
    assert outcome.state == HealthState.OPEN
    env.now += 29
    assert not await ph.is_available(p)
    env.now += 2
    assert await ph.is_available(p)


@pytest.mark.asyncio
async def test_stuck_half_open_probe_frees_the_slot(env: Clock) -> None:
    p = provider()
    for _ in range(5):
        await ph.record_failure(p, status_error(500))
    env.now += 31
    assert await ph.is_available(p)
    env.now += ph.HALF_OPEN_PROBE_TIMEOUT_SECONDS + 1
    assert await ph.is_available(p)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403])
async def test_auth_error_opens_for_an_hour_with_error_log_and_alert(
    env: Clock, status: int, caplog: pytest.LogCaptureFixture
) -> None:
    p = provider()
    with caplog.at_level(logging.ERROR, logger="backend.llm.provider_health"):
        outcome = await ph.record_failure(p, status_error(status))
    assert (outcome.kind, outcome.state, outcome.alert) == (FailureKind.AUTH, HealthState.OPEN, True)
    assert any(r.levelno == logging.ERROR and "llm_provider_auth_failed" in r.getMessage() for r in caplog.records)
    env.now += 59 * 60
    assert not await ph.is_available(p)
    env.now += 61
    assert await ph.is_available(p)


@pytest.mark.asyncio
async def test_model_not_found_opens_for_an_hour_with_alert(env: Clock) -> None:
    p = provider()
    outcome = await ph.record_failure(p, status_error(404, "model not found"))
    assert (outcome.state, outcome.alert) == (HealthState.OPEN, True)
    env.now += 30 * 60
    assert not await ph.is_available(p)


@pytest.mark.asyncio
async def test_400_skips_for_this_call_only_without_marking_unhealthy(env: Clock) -> None:
    p = provider()
    for _ in range(10):
        outcome = await ph.record_failure(p, status_error(400, "unsupported parameter"))
        assert (outcome.kind, outcome.state) == (FailureKind.BAD_REQUEST, HealthState.OK)
    assert await ph.is_available(p)


@pytest.mark.asyncio
async def test_success_resets_failure_count(env: Clock) -> None:
    p = provider()
    for _ in range(4):
        await ph.record_failure(p, status_error(500))
    await ph.record_success(p)
    outcome = await ph.record_failure(p, status_error(500))
    assert outcome.state == HealthState.OK


@pytest.mark.asyncio
async def test_providers_are_isolated(env: Clock) -> None:
    await ph.record_failure(provider(1), status_error(401))
    assert not await ph.is_available(provider(1))
    assert await ph.is_available(provider(2))


# --- budgets -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rpm_budget_skips_provider_before_it_would_429(env: Clock) -> None:
    p = provider(rpm=2)
    assert await ph.try_consume_budget(p)
    assert await ph.try_consume_budget(p)
    assert not await ph.try_consume_budget(p)
    env.now += 60
    assert await ph.try_consume_budget(p)


@pytest.mark.asyncio
async def test_rpd_budget_resets_on_the_next_utc_day(env: Clock) -> None:
    env.now = 1_800_000_000.0 - (1_800_000_000 % 86_400) + 3600  # 01:00 UTC
    p = provider(rpd=1)
    assert await ph.try_consume_budget(p)
    env.now += 3600
    assert not await ph.try_consume_budget(p)
    env.now += 86_400
    assert await ph.try_consume_budget(p)


@pytest.mark.asyncio
async def test_no_budget_configured_never_skips(env: Clock) -> None:
    p = provider()
    for _ in range(100):
        assert await ph.try_consume_budget(p)


def test_v1_global_circuit_breaker_is_gone() -> None:
    from backend import model_provider

    for name in ("is_circuit_open", "record_llm_failure", "record_llm_success"):
        assert not hasattr(model_provider, name)
