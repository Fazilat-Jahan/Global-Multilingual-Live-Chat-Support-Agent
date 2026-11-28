"""Chunk 19.14a (spec 6.1.1, 15): metadata.llm_provider/llm_model on
assistant messages, provider-labelled LLM metrics, /health llm state."""

from typing import Any

import httpx
import openai
import pytest
from agents import Agent, Model, ModelResponse
from agents.usage import Usage
from fastapi.testclient import TestClient
from openai.types.responses import ResponseOutputMessage, ResponseOutputText
from prometheus_client import REGISTRY

from backend.agents.triage import triage_agent
from backend.api import health
from backend.guardrails.context import SupportContext
from backend.guardrails.runner import TurnOutcome, run_turn
from backend.llm import provider_health as ph
from backend.llm.fallback_model import FallbackChatModel, TurnLLMUsage, current_turn_llm
from backend.llm.provider_config import ProviderChain, ProviderConfig
from backend.observability import metrics
from backend.services import conversation_service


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


@pytest.fixture(autouse=True)
def shared_state(monkeypatch: pytest.MonkeyPatch) -> None:
    redis = FakeRedis()
    monkeypatch.setattr(ph, "get_redis_client", lambda: redis)
    ph.reset_memory_state()


def text_response(text: str) -> ModelResponse:
    message = ResponseOutputMessage(
        id="msg_1",
        type="message",
        role="assistant",
        status="completed",
        content=[ResponseOutputText(type="output_text", text=text, annotations=[])],
    )
    return ModelResponse(output=[message], usage=Usage(), response_id=None)


def status_error(status: int, message: str = "error") -> openai.APIStatusError:
    request = httpx.Request("POST", "https://x/chat/completions")
    return openai.APIStatusError(message, response=httpx.Response(status, request=request), body=None)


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


def provider(index: int, name: str) -> ProviderConfig:
    return ProviderConfig(index=index, name=name, base_url="https://x", api_key="k", model=f"{name}-model", tier="free")


def chain_model(providers: list[ProviderConfig], scripts: list[list[Any]]) -> FallbackChatModel:
    fakes = {p.index: FakeModel(s) for p, s in zip(providers, scripts, strict=True)}
    return FallbackChatModel(
        chain_loader=lambda: ProviderChain(providers=tuple(providers)), model_factory=lambda p: fakes[p.index]
    )


def counter(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


@pytest.mark.asyncio
async def test_turn_records_which_provider_answered_and_metadata_carries_it():
    providers = [provider(1, "obs-paid"), provider(2, "obs-free")]
    model = chain_model(
        providers, [[status_error(429, "quota exceeded")], [text_response("Hello! How can I help you today?")]]
    )
    agent = Agent(name="Triage Agent", instructions="x", model=model)

    outcome = await run_turn(agent, "hello", SupportContext(session_id="s"))

    usage = current_turn_llm.get()
    assert usage is not None and (usage.provider, usage.model) == ("obs-free", "obs-free-model")
    metadata = conversation_service._assistant_metadata(outcome)
    assert metadata["llm_provider"] == "obs-free"
    assert metadata["llm_model"] == "obs-free-model"


def test_metadata_has_no_provider_when_no_model_answered():
    current_turn_llm.set(TurnLLMUsage())
    outcome = TurnOutcome(triage_agent, "blocked", True, "prompt_injection", None)
    assert "llm_provider" not in conversation_service._assistant_metadata(outcome)


@pytest.mark.asyncio
async def test_metrics_count_requests_per_provider_and_failovers():
    providers = [provider(1, "met-paid"), provider(2, "met-free")]
    model = chain_model(providers, [[status_error(429, "quota exceeded")], [text_response("All done, thank you.")]])
    before_fail = counter("llm_requests_total", provider="met-paid", model="met-paid-model", status="quota_429")
    before_ok = counter("llm_requests_total", provider="met-free", model="met-free-model", status="success")
    before_failover = counter("llm_failover_total", **{"from": "met-paid", "to": "met-free", "reason": "quota_429"})

    agent = Agent(name="Triage Agent", instructions="x", model=model)
    await run_turn(agent, "hello", SupportContext(session_id="s"))

    assert counter("llm_requests_total", provider="met-paid", model="met-paid-model", status="quota_429") == (
        before_fail + 1
    )
    assert counter("llm_requests_total", provider="met-free", model="met-free-model", status="success") == (
        before_ok + 1
    )
    assert counter("llm_failover_total", **{"from": "met-paid", "to": "met-free", "reason": "quota_429"}) == (
        before_failover + 1
    )


def test_metrics_endpoint_exposes_new_llm_series():
    from backend.main import app

    metrics.llm_failover_total.labels(**{"from": "a", "to": "b", "reason": "quota_429"}).inc(0)
    metrics.llm_requests_total.labels(provider="a", model="m", status="success").inc(0)
    with TestClient(app) as client:
        body = client.get("/metrics").text
    assert 'llm_requests_total{model="m",provider="a",status="success"}' in body
    assert 'llm_failover_total{from="a",reason="quota_429",to="b"}' in body


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "states,expected",
    [((True, True), "ok"), ((False, True), "degraded"), ((False, False), "down"), ((True, False), "ok")],
)
async def test_health_llm_reflects_provider_states(monkeypatch: pytest.MonkeyPatch, states, expected):
    providers = [provider(1, "h-paid"), provider(2, "h-free")]
    monkeypatch.setattr(
        "backend.llm.provider_config.load_provider_chain", lambda _s: ProviderChain(providers=tuple(providers))
    )
    by_name = dict(zip(("h-paid", "h-free"), states, strict=True))

    async def healthy(p: ProviderConfig) -> bool:
        return by_name[p.name]

    monkeypatch.setattr("backend.llm.provider_health.is_healthy_now", healthy)
    assert await health._check_model_provider() == expected


@pytest.mark.asyncio
async def test_is_healthy_now_does_not_claim_the_half_open_probe(monkeypatch: pytest.MonkeyPatch):
    p = provider(1, "probe")
    clock = [1000.0]
    monkeypatch.setattr(ph, "_now", lambda: clock[0])
    for _ in range(5):
        await ph.record_failure(p, status_error(500))
    assert not await ph.is_healthy_now(p)
    clock[0] += 31
    assert await ph.is_healthy_now(p)
    assert await ph.is_healthy_now(p)
    assert await ph.is_available(p)  # the probe slot was still free
