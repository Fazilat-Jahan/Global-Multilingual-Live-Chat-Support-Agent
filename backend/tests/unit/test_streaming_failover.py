"""Chunk 19.12: streaming failover (spec 6.1.1, 9.2) with fake providers.

- failure before the first text delta → silent switch, no retraction;
- failure mid-stream → response_retracted{reason:"provider_switch",
  replacement:""} then fresh deltas from the next provider.
"""

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import httpx
import openai
import pytest
from agents import Agent, Model, ModelResponse, ModelSettings, ModelTracing
from openai.types.responses import (
    Response,
    ResponseCompletedEvent,
    ResponseOutputMessage,
    ResponseOutputText,
    ResponseTextDeltaEvent,
)

from backend.guardrails.context import SupportContext
from backend.guardrails.runner import stream_turn
from backend.llm import fallback_model as fm
from backend.llm import provider_health as ph
from backend.llm.fallback_model import AllProvidersUnavailable, FallbackChatModel, ProviderSwitchEvent
from backend.llm.provider_config import ProviderChain, ProviderConfig
from backend.model_provider import DEGRADED_MESSAGE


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


def status_error(status: int, message: str = "error") -> openai.APIStatusError:
    request = httpx.Request("POST", "https://x/chat/completions")
    return openai.APIStatusError(message, response=httpx.Response(status, request=request), body=None)


def delta(text: str, seq: int = 0) -> ResponseTextDeltaEvent:
    return ResponseTextDeltaEvent(
        content_index=0,
        delta=text,
        item_id="msg_1",
        logprobs=[],
        output_index=0,
        sequence_number=seq,
        type="response.output_text.delta",
    )


def completed(text: str) -> ResponseCompletedEvent:
    message = ResponseOutputMessage(
        id="msg_1",
        type="message",
        role="assistant",
        status="completed",
        content=[ResponseOutputText(type="output_text", text=text, annotations=[])],
    )
    response = Response(
        id="resp_1",
        created_at=0,
        model="fake",
        object="response",
        output=[message],
        parallel_tool_calls=False,
        tool_choice="auto",
        tools=[],
    )
    return ResponseCompletedEvent(response=response, sequence_number=99, type="response.completed")


class Hang:
    """Script step: never yields (simulates no first token)."""


class FakeStreamModel(Model):
    def __init__(self, script: list[Any]) -> None:
        self.script = script
        self.calls = 0
        self.inputs: list[Any] = []

    async def get_response(self, *args: Any, **kwargs: Any) -> ModelResponse:
        raise NotImplementedError

    async def stream_response(self, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        self.calls += 1
        self.inputs.append(args[1])
        for step in self.script:
            if isinstance(step, BaseException):
                raise step
            if isinstance(step, Hang):
                await asyncio.sleep(3600)
            yield step


def provider(index: int, **kw: Any) -> ProviderConfig:
    base = {"name": f"p{index}", "base_url": "https://x", "api_key": f"k{index}", "model": f"m{index}", "tier": "free"}
    return ProviderConfig(index=index, **{**base, **kw})


def build(*scripts: list[Any]):
    providers = [provider(i + 1) for i in range(len(scripts))]
    fakes = {p.index: FakeStreamModel(s) for p, s in zip(providers, scripts, strict=True)}
    model = FallbackChatModel(
        chain_loader=lambda: ProviderChain(providers=tuple(providers)), model_factory=lambda p: fakes[p.index]
    )
    return model, fakes, providers


async def collect(model: FallbackChatModel) -> list[Any]:
    stream = model.stream_response(
        "sys",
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
    return [event async for event in stream]


def types(events: list[Any]) -> list[str]:
    return [getattr(e, "type", "?") for e in events]


@pytest.mark.asyncio
async def test_failure_before_first_delta_switches_silently():
    model, fakes, _ = build([status_error(429, "quota")], [delta("Hello"), completed("Hello")])
    events = await collect(model)
    assert types(events) == ["response.output_text.delta", "response.completed"]
    assert not any(isinstance(e, ProviderSwitchEvent) for e in events)


@pytest.mark.asyncio
async def test_mid_stream_failure_emits_provider_switch_then_fresh_stream():
    model, fakes, providers = build(
        [delta("Hel"), status_error(503, "high demand")], [delta("Hello there"), completed("Hello there")]
    )
    events = await collect(model)
    assert types(events) == [
        "response.output_text.delta",
        "llm.provider_switch",
        "response.output_text.delta",
        "response.completed",
    ]
    health = await ph.get_health(providers[0])
    assert health.failures  # counted toward provider 1's breaker


@pytest.mark.asyncio
async def test_time_to_first_token_timeout_switches_silently(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(fm, "PRIMARY_TTFT_SECONDS", 0.05)
    model, fakes, _ = build([Hang()], [delta("fast"), completed("fast")])
    events = await collect(model)
    assert types(events) == ["response.output_text.delta", "response.completed"]


@pytest.mark.asyncio
async def test_cooling_provider_is_not_streamed_from():
    model, fakes, providers = build([delta("x"), completed("x")], [delta("y"), completed("y")])
    await ph.record_failure(providers[0], status_error(429, "rate limited"))
    await collect(model)
    assert fakes[1].calls == 0 and fakes[2].calls == 1


@pytest.mark.asyncio
async def test_all_providers_failing_while_streaming_raises():
    model, _, _ = build([status_error(401)], [delta("a"), status_error(500)])
    with pytest.raises(AllProvidersUnavailable):
        await collect(model)


@pytest.mark.asyncio
async def test_stream_turn_retracts_partial_text_and_streams_replacement():
    """End to end through the real Agents SDK streaming loop."""
    model, _, _ = build(
        [delta("Our return pol"), status_error(503)],
        [
            delta("Returns are accepted "),
            delta("within 14 days.", 1),
            completed("Returns are accepted within 14 days."),
        ],
    )
    agent = Agent(name="RAG Agent", instructions="answer", model=model)

    events = [e async for e in stream_turn(agent, "return policy?", SupportContext(session_id="s"))]
    kinds = [e.kind for e in events]

    retract_at = kinds.index("response_retracted")
    assert events[retract_at].payload == {"reason": "provider_switch", "replacement": ""}
    assert kinds.index("response_delta") < retract_at  # the partial text was streamed first
    after = [e.payload["delta"] for e in events[retract_at:] if e.kind == "response_delta"]
    assert "".join(after) == "Returns are accepted within 14 days."
    completed_event = next(e for e in events if e.kind == "response_completed")
    assert completed_event.payload["text"] == "Returns are accepted within 14 days."


@pytest.mark.asyncio
async def test_stream_turn_all_providers_down_sends_degraded_message():
    model, _, _ = build([status_error(429, "quota")])
    agent = Agent(name="Triage Agent", instructions="x", model=model)
    events = [e async for e in stream_turn(agent, "hi", SupportContext(session_id="s"))]
    completed_event = next(e for e in events if e.kind == "response_completed")
    assert completed_event.payload["text"] == DEGRADED_MESSAGE
    outcome = events[-1].payload["outcome"]
    assert outcome.block_reason == "llm_unavailable"


@pytest.mark.parametrize(
    "text,language",
    [
        ("¿Cuál es su política de devoluciones para los pedidos?", "es"),
        ("ما هي سياسة الإرجاع الخاصة بكم من فضلك؟", "ar"),
        ("آپ کی واپسی کی پالیسی کیا ہے؟ براہ کرم بتائیں", "ur"),
        ("What is your return policy for orders?", "en"),
    ],
)
def test_degraded_message_is_in_the_customers_language(text: str, language: str):
    from backend.model_provider import DEGRADED_MESSAGES, degraded_message_for

    assert degraded_message_for(text) == DEGRADED_MESSAGES[language]


@pytest.mark.asyncio
async def test_stream_turn_degraded_message_follows_customer_language():
    from backend.model_provider import DEGRADED_MESSAGES

    model, _, _ = build([status_error(429, "quota")])
    agent = Agent(name="Triage Agent", instructions="x", model=model)
    message = "¿Cuál es su política de devoluciones para los pedidos?"
    events = [e async for e in stream_turn(agent, message, SupportContext(session_id="s"))]
    completed_event = next(e for e in events if e.kind == "response_completed")
    assert completed_event.payload["text"] == DEGRADED_MESSAGES["es"]


@pytest.mark.asyncio
async def test_streamed_calls_do_not_replay_earlier_reasoning():
    model, fakes, _ = build([])
    history = [
        {"role": "user", "content": "hi"},
        {"type": "reasoning", "id": "rs_1", "summary": []},
        {"type": "function_call", "call_id": "call_1", "name": "transfer_to_rag_agent", "arguments": "{}"},
    ]
    stream = model.stream_response(
        "sys",
        history,
        ModelSettings(),
        [],
        None,
        [],
        ModelTracing.DISABLED,
        previous_response_id=None,
        conversation_id=None,
        prompt=None,
    )
    async for _ in stream:
        pass
    assert all(item.get("type") != "reasoning" for item in fakes[1].inputs[0])


class SequencedStreamModel(FakeStreamModel):
    """A different scripted stream per call."""

    def __init__(self, scripts: list[list[Any]]) -> None:
        super().__init__([])
        self.scripts = scripts

    async def stream_response(self, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        self.calls += 1
        for step in self.scripts[self.calls - 1]:
            yield step


def _model_with(fakes: dict[int, Model]) -> FallbackChatModel:
    providers = [provider(index) for index in fakes]
    return FallbackChatModel(
        chain_loader=lambda: ProviderChain(providers=tuple(providers)), model_factory=lambda p: fakes[p.index]
    )


@pytest.mark.asyncio
async def test_empty_stream_is_retried_silently_on_the_same_provider():
    first = SequencedStreamModel([[completed("")], [delta("Hi"), completed("Hi")]])
    events = await collect(_model_with({1: first}))
    assert first.calls == 2
    assert not any(isinstance(e, ProviderSwitchEvent) for e in events)
    assert [e.delta for e in events if getattr(e, "type", "") == "response.output_text.delta"] == ["Hi"]
    assert sum(1 for e in events if getattr(e, "type", "") == "response.completed") == 1


@pytest.mark.asyncio
async def test_empty_stream_twice_switches_provider_silently():
    first = SequencedStreamModel([[completed("")], [completed(" ")]])
    second = SequencedStreamModel([[delta("From p2"), completed("From p2")]])
    events = await collect(_model_with({1: first, 2: second}))
    assert first.calls == 2 and second.calls == 1
    assert not any(isinstance(e, ProviderSwitchEvent) for e in events)
    assert [e.delta for e in events if getattr(e, "type", "") == "response.output_text.delta"] == ["From p2"]
