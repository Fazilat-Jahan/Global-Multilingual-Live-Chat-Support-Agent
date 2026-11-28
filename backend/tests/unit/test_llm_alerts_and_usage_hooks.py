"""Chunk 19.14b: team alerts (max 1 per provider per hour) after 401/403 or
5 minutes on a fallback, and the usage/alert hooks fired by
FallbackChatModel."""

from typing import Any

import httpx
import openai
import pytest
from agents import Model, ModelResponse, ModelSettings, ModelTracing
from agents.usage import Usage
from openai.types.responses import ResponseOutputMessage, ResponseOutputText
from redis.exceptions import ConnectionError as RedisConnectionError

from backend.llm import provider_health as ph
from backend.llm.fallback_model import AllProvidersUnavailable, FallbackChatModel
from backend.llm.provider_config import ProviderChain, ProviderConfig
from backend.services import llm_alert_service as alerts


class FakeRedis:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.counters: dict[str, int] = {}

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        if nx and key in self.data:
            return False
        self.data[key] = value
        return True

    async def delete(self, key: str) -> None:
        self.data.pop(key, None)

    async def incr(self, key: str) -> int:
        self.counters[key] = self.counters.get(key, 0) + 1
        return self.counters[key]

    async def expire(self, key: str, seconds: int) -> None:
        return None


class DownRedis:
    def __getattr__(self, _name: str):
        async def _fail(*_a: Any, **_k: Any) -> None:
            raise RedisConnectionError("down")

        return _fail


@pytest.fixture
def delivered(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    sent: list[tuple[str, str]] = []

    async def fake_deliver(subject: str, body: str) -> list[str]:
        sent.append((subject, body))
        return ["slack"]

    monkeypatch.setattr(alerts, "_deliver", fake_deliver)
    alerts.reset_memory_state()
    return sent


@pytest.fixture(params=["redis", "redis_down"])
def clock(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [1_800_000_000.0]
    client = FakeRedis() if request.param == "redis" else DownRedis()
    monkeypatch.setattr(alerts, "get_redis_client", lambda: client)
    monkeypatch.setattr(alerts, "_now", lambda: now[0])
    alerts.reset_memory_state()
    return now


@pytest.mark.asyncio
async def test_auth_alert_is_sent_once_per_provider_per_hour(clock, delivered):
    assert await alerts.send_provider_alert("auth", "gemini-paid")
    assert not await alerts.send_provider_alert("auth", "gemini-paid")
    assert await alerts.send_provider_alert("auth", "groq")
    assert len(delivered) == 2
    subject, body = delivered[0]
    assert "gemini-paid" in subject and "401/403" in body


@pytest.mark.asyncio
async def test_fallback_alert_after_five_minutes_and_reset_by_primary(clock, delivered):
    await alerts.note_served("gemini-free", primary="gemini-paid")
    clock[0] += 299
    await alerts.note_served("gemini-free", primary="gemini-paid")
    assert delivered == []
    clock[0] += 2
    await alerts.note_served("gemini-free", primary="gemini-paid")
    assert len(delivered) == 1
    assert "gemini-free" in delivered[0][1] and "gemini-paid" in delivered[0][1]


@pytest.mark.asyncio
async def test_primary_serving_resets_the_fallback_timer(clock, delivered):
    await alerts.note_served("gemini-free", primary="gemini-paid")
    clock[0] += 200
    await alerts.note_served("gemini-paid", primary="gemini-paid")
    clock[0] += 200
    await alerts.note_served("gemini-free", primary="gemini-paid")
    assert delivered == []


def test_alert_templates_are_fixed_and_name_only_providers():
    for reason, template in alerts.TEMPLATES.items():
        text = template.format(provider="P", fallback="F")
        assert "{" not in text, reason
    assert set(alerts.TEMPLATES) == {"auth", "model_not_found", "serving_from_fallback"}


# --- hooks fired by FallbackChatModel ---------------------------------------


def text_response(text: str, input_tokens: int = 0, output_tokens: int = 0) -> ModelResponse:
    message = ResponseOutputMessage(
        id="m",
        type="message",
        role="assistant",
        status="completed",
        content=[ResponseOutputText(type="output_text", text=text, annotations=[])],
    )
    usage = Usage(requests=1, input_tokens=input_tokens, output_tokens=output_tokens, total_tokens=0)
    return ModelResponse(output=[message], usage=usage, response_id=None)


def status_error(status: int) -> openai.APIStatusError:
    request = httpx.Request("POST", "https://x")
    return openai.APIStatusError("err", response=httpx.Response(status, request=request), body=None)


class FakeModel(Model):
    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)

    async def get_response(self, *args: Any, **kwargs: Any) -> ModelResponse:
        result = self.script.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result

    def stream_response(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError


@pytest.fixture
def health_redis(monkeypatch: pytest.MonkeyPatch) -> None:
    redis = FakeRedis()
    monkeypatch.setattr(ph, "get_redis_client", lambda: redis)
    ph.reset_memory_state()


async def call(model: FallbackChatModel) -> ModelResponse:
    return await model.get_response(
        None,
        "hi",
        ModelSettings(),
        [],
        None,
        [],
        ModelTracing.DISABLED,
        previous_response_id=None,
        conversation_id=None,
        prompt=None,
    )


def build(scripts: list[list[Any]]) -> FallbackChatModel:
    providers = [
        ProviderConfig(
            index=i + 1, name=f"hook{i + 1}", base_url="https://x", api_key="k", model=f"m{i + 1}", tier="free"
        )
        for i in range(len(scripts))
    ]
    fakes = {p.index: FakeModel(s) for p, s in zip(providers, scripts, strict=True)}
    return FallbackChatModel(
        chain_loader=lambda: ProviderChain(providers=tuple(providers)), model_factory=lambda p: fakes[p.index]
    )


@pytest.mark.asyncio
async def test_401_fires_usage_failure_and_auth_alert_then_success_records_tokens(health_redis, spawned):
    model = build([[status_error(401)], [text_response("ok", input_tokens=12, output_tokens=7)]])
    await call(model)

    names = [name for name, _ in spawned]
    assert names == ["record_llm_call", "send_provider_alert", "record_llm_call", "note_served"]
    failure, alert, success, served = (args for _, args in spawned)
    assert (failure["provider"], failure["succeeded"]) == ("hook1", False)
    assert (alert["reason"], alert["provider"]) == ("auth", "hook1")
    assert (success["provider"], success["succeeded"], success["input_tokens"], success["output_tokens"]) == (
        "hook2",
        True,
        12,
        7,
    )
    assert (served["provider"], served["primary"]) == ("hook2", "hook1")


@pytest.mark.asyncio
async def test_quota_failure_records_usage_without_alert(health_redis, spawned):
    model = build([[status_error(429)]])
    with pytest.raises(AllProvidersUnavailable):
        await call(model)
    assert [name for name, _ in spawned] == ["record_llm_call"]


@pytest.mark.asyncio
async def test_unknown_alert_reason_is_rejected(delivered):
    with pytest.raises(ValueError):
        await alerts.send_provider_alert("nope", "p")
