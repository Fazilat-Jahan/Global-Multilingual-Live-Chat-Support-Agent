"""Chunk 19.11: FallbackChatModel with fake providers (no network)."""

from collections.abc import AsyncIterator
from typing import Any

import httpx
import openai
import pytest
from agents import Agent, FunctionTool, Model, ModelResponse, ModelSettings, ModelTracing, RunConfig, Runner, handoff
from agents.usage import Usage
from openai.types.responses import ResponseFunctionToolCall, ResponseOutputMessage, ResponseOutputText

from backend.guardrails.context import SupportContext
from backend.guardrails.runner import run_turn
from backend.llm import fallback_model as fm
from backend.llm import provider_health as ph
from backend.llm.fallback_model import AllProvidersUnavailable, FallbackChatModel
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
    monkeypatch.setattr(fm, "QUICK_RETRY_DELAY_SECONDS", 0)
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


def tool_call_response(name: str, call_id: str = "call_1", arguments: str = "{}") -> ModelResponse:
    call = ResponseFunctionToolCall(type="function_call", name=name, call_id=call_id, arguments=arguments)
    return ModelResponse(output=[call], usage=Usage(), response_id=None)


def status_error(status: int, message: str = "error") -> openai.APIStatusError:
    request = httpx.Request("POST", "https://x/chat/completions")
    return openai.APIStatusError(message, response=httpx.Response(status, request=request), body=None)


class FakeModel(Model):
    """Pops one scripted result per call: a ModelResponse, or an exception."""

    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)
        self.calls: list[dict[str, Any]] = []

    async def get_response(
        self,
        system_instructions,
        input,
        model_settings,
        tools,
        output_schema,
        handoffs,
        tracing,
        *,
        previous_response_id,
        conversation_id,
        prompt,
    ) -> ModelResponse:
        self.calls.append({"settings": model_settings, "tools": tools, "input": input, "handoffs": handoffs})
        result = self.script.pop(0) if self.script else text_response("default")
        if isinstance(result, BaseException):
            raise result
        return result

    def stream_response(self, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        raise NotImplementedError


def provider(index: int, **kw: Any) -> ProviderConfig:
    base = {"name": f"p{index}", "base_url": "https://x", "api_key": f"k{index}", "model": f"m{index}", "tier": "free"}
    return ProviderConfig(index=index, **{**base, **kw})


def build(*scripts: list[Any], providers: list[ProviderConfig] | None = None):
    providers = providers or [provider(i + 1) for i in range(len(scripts))]
    fakes = {p.index: FakeModel(script) for p, script in zip(providers, scripts, strict=True)}
    model = FallbackChatModel(
        chain_loader=lambda: ProviderChain(providers=tuple(providers)), model_factory=lambda p: fakes[p.index]
    )
    return model, fakes, providers


async def call(model: FallbackChatModel, settings: ModelSettings | None = None, tools: list | None = None):
    return await model.get_response(
        "sys",
        "hello",
        settings or ModelSettings(),
        tools or [],
        None,
        [],
        ModelTracing.DISABLED,
        previous_response_id=None,
        conversation_id=None,
        prompt=None,
    )


def output_text(response: ModelResponse) -> str:
    message = response.output[0]
    assert isinstance(message, ResponseOutputMessage)
    part = message.content[0]
    assert isinstance(part, ResponseOutputText)
    return part.text


@pytest.mark.asyncio
async def test_primary_quota_429_second_provider_answers_in_the_same_call():
    model, fakes, _ = build([status_error(429, "You exceeded your current quota")], [text_response("from #2")])
    response = await call(model)
    assert output_text(response) == "from #2"
    assert len(fakes[1].calls) == 1  # no retry on 429
    assert len(fakes[2].calls) == 1


@pytest.mark.asyncio
async def test_cooling_provider_is_skipped_with_zero_requests():
    model, fakes, providers = build([], [text_response("a"), text_response("b")])
    await ph.record_failure(providers[0], status_error(429, "rate limited"))
    await call(model)
    await call(model)
    assert fakes[1].calls == []
    assert len(fakes[2].calls) == 2


@pytest.mark.asyncio
async def test_failed_provider_costs_nothing_on_later_calls():
    model, fakes, _ = build([status_error(401)], [text_response("a"), text_response("b")])
    await call(model)
    await call(model)
    assert len(fakes[1].calls) == 1


@pytest.mark.asyncio
async def test_timeout_gets_one_quick_retry_on_same_provider():
    timeout = openai.APITimeoutError(request=httpx.Request("POST", "https://x"))
    model, fakes, _ = build([timeout, text_response("retried ok")], [text_response("unused")])
    assert output_text(await call(model)) == "retried ok"
    assert len(fakes[1].calls) == 2 and fakes[2].calls == []


@pytest.mark.asyncio
async def test_5xx_twice_moves_to_next_provider():
    model, fakes, _ = build([status_error(503), status_error(503)], [text_response("fallback")])
    assert output_text(await call(model)) == "fallback"
    assert len(fakes[1].calls) == 2


@pytest.mark.asyncio
async def test_400_tries_next_provider_without_marking_unhealthy():
    model, fakes, providers = build(
        [status_error(400, "bad tool schema"), text_response("p1 later")], [text_response("p2")]
    )
    assert output_text(await call(model)) == "p2"
    assert await ph.is_available(providers[0])
    assert output_text(await call(model)) == "p1 later"


@pytest.mark.asyncio
async def test_rpm_budget_skips_provider_before_it_would_429():
    providers = [provider(1, rpm=1), provider(2)]
    model, fakes, _ = build([text_response("a"), text_response("b")], [text_response("c")], providers=providers)
    await call(model)
    await call(model)
    assert len(fakes[1].calls) == 1 and len(fakes[2].calls) == 1


@pytest.mark.asyncio
async def test_provider_without_key_is_skipped():
    providers = [provider(1, api_key=""), provider(2)]
    model, fakes, _ = build([text_response("x")], [text_response("y")], providers=providers)
    assert output_text(await call(model)) == "y"
    assert fakes[1].calls == []


@pytest.mark.asyncio
async def test_all_providers_down_raises():
    model, _, _ = build([status_error(429, "quota")], [status_error(401)])
    with pytest.raises(AllProvidersUnavailable):
        await call(model)


@pytest.mark.asyncio
async def test_unexpected_non_provider_errors_propagate():
    model, fakes, _ = build([ValueError("bug")], [text_response("unused")])
    with pytest.raises(ValueError):
        await call(model)
    assert fakes[2].calls == []


@pytest.mark.asyncio
async def test_model_settings_are_shaped_per_provider():
    providers = [
        provider(1),
        provider(2, flags=frozenset({"no_parallel_tools", "no_temperature"}), max_output_tokens=256),
    ]
    model, fakes, _ = build([status_error(429, "quota")], [text_response("ok")], providers=providers)
    await call(model, ModelSettings(parallel_tool_calls=True, temperature=0.7))
    assert fakes[1].calls[0]["settings"].parallel_tool_calls is True
    shaped = fakes[2].calls[0]["settings"]
    assert (shaped.parallel_tool_calls, shaped.temperature, shaped.max_tokens) == (None, None, 256)


@pytest.mark.asyncio
async def test_temperature_override_and_strict_schema_stripping():
    tool = FunctionTool(
        name="t",
        description="d",
        params_json_schema={"type": "object", "properties": {}},
        on_invoke_tool=lambda ctx, args: _noop(),
        strict_json_schema=True,
    )
    providers = [provider(1, flags=frozenset({"no_strict_schema"}), temperature=0.2)]
    model, fakes, _ = build([text_response("ok")], providers=providers)
    await call(model, ModelSettings(temperature=0.9), tools=[tool])
    sent = fakes[1].calls[0]
    assert sent["settings"].temperature == 0.2
    assert sent["tools"][0].strict_json_schema is False
    assert tool.strict_json_schema is True  # the shared tool is untouched


async def _noop() -> str:
    return ""


@pytest.mark.asyncio
async def test_no_strict_schema_also_relaxes_handoffs():
    """Regression: Groq returned 400 "'required' present but 'properties' is
    missing" for every handoff (strict: true + empty properties) even with
    the no_strict_schema flag, so every Triage turn failed over."""
    from backend.agents.rag import rag_agent

    handoff_obj = handoff(rag_agent)
    assert handoff_obj.strict_json_schema is True
    providers = [provider(1, flags=frozenset({"no_strict_schema"}))]
    model, fakes, _ = build([text_response("ok")], providers=providers)
    await model.get_response(
        "sys",
        "hello",
        ModelSettings(),
        [],
        None,
        [handoff_obj],
        ModelTracing.DISABLED,
        previous_response_id=None,
        conversation_id=None,
        prompt=None,
    )
    assert fakes[1].calls[0]["handoffs"][0].strict_json_schema is False
    assert handoff_obj.strict_json_schema is True  # the shared handoff is untouched


@pytest.mark.asyncio
async def test_earlier_reasoning_items_are_not_replayed_to_the_provider():
    """Regression: Triage's reasoning ("no reply needed, just handoff") was
    replayed into the RAG step; gpt-oss on Groq then never searched the KB
    (400 tool_use_failed). Reasoning items are dropped from provider input,
    in both get_response and stream_response."""
    history = [
        {"role": "user", "content": "Aapki return policy kya hai?"},
        {"type": "reasoning", "id": "rs_1", "summary": [{"type": "summary_text", "text": "Hindi. just handoff"}]},
        {"type": "function_call", "call_id": "call_1", "name": "transfer_to_rag_agent", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "call_1", "output": "{}"},
    ]
    model, fakes, _ = build([text_response("ok")])
    await model.get_response(
        "sys",
        list(history),
        ModelSettings(),
        [],
        None,
        [],
        ModelTracing.DISABLED,
        previous_response_id=None,
        conversation_id=None,
        prompt=None,
    )
    sent = fakes[1].calls[0]["input"]
    assert [item.get("type") for item in sent] == [None, "function_call", "function_call_output"]
    assert fm.strip_reasoning("plain text") == "plain text"


def test_strict_providers_keep_handoffs_strict():
    from backend.agents.rag import rag_agent
    from backend.llm.fallback_model import shape_handoffs

    handoff_obj = handoff(rag_agent)
    assert shape_handoffs([handoff_obj], provider(1))[0] is handoff_obj


@pytest.mark.asyncio
async def test_tool_call_ids_are_normalized_to_provider_neutral_strings():
    model, _, _ = build([tool_call_response("search", call_id="")], [])
    response = await call(model)
    item = response.output[0]
    assert isinstance(item, ResponseFunctionToolCall)
    assert item.call_id.startswith("call_") and len(item.call_id) <= 40

    model, _, _ = build([tool_call_response("search", call_id="call_keep-me_1")], [])
    item = (await call(model)).output[0]
    assert isinstance(item, ResponseFunctionToolCall) and item.call_id == "call_keep-me_1"


@pytest.mark.asyncio
async def test_mixed_provider_handoff_turn_completes():
    """Triage runs on #1 and hands off; #1 then runs out of quota, so the
    specialist's step runs on #2 within the same turn."""
    model, fakes, _ = build(
        [tool_call_response("transfer_to_specialist", call_id="call_h1"), status_error(429, "quota exceeded")],
        [text_response("answered by #2")],
    )
    specialist = Agent(name="Specialist", instructions="answer", model=model)
    triage = Agent(name="Triage", instructions="route", model=model, handoffs=[specialist])

    result = await Runner.run(triage, "hi", run_config=RunConfig(tracing_disabled=True))

    assert result.final_output == "answered by #2"
    assert result.last_agent is specialist
    assert len(fakes[1].calls) == 2 and len(fakes[2].calls) == 1


@pytest.mark.asyncio
async def test_runner_turns_all_providers_down_into_degraded_message(monkeypatch: pytest.MonkeyPatch):
    model, _, _ = build([status_error(429, "quota")])
    agent = Agent(name="Triage Agent", instructions="x", model=model)
    outcome = await run_turn(agent, "hello", SupportContext(session_id="s"))
    assert outcome.output_text == DEGRADED_MESSAGE
    assert outcome.blocked and outcome.block_reason == "llm_unavailable"


def test_every_agent_uses_the_fallback_chat_model():
    from backend.agents.escalation import escalation_agent
    from backend.agents.rag import rag_agent
    from backend.agents.triage import triage_agent
    from backend.model_provider import chat_model

    assert isinstance(chat_model, FallbackChatModel)
    for agent in (triage_agent, rag_agent, escalation_agent):
        assert agent.model is chat_model


# --- empty model output (live finding: gpt-oss returned a reply with no text) ---


@pytest.mark.asyncio
async def test_empty_output_is_retried_once_on_the_same_provider():
    model, fakes, _ = build([text_response("  "), text_response("Answer")], [text_response("unused")])
    response = await call(model)
    assert output_text(response) == "Answer"
    assert len(fakes[1].calls) == 2 and not fakes[2].calls


@pytest.mark.asyncio
async def test_empty_output_twice_fails_over_without_marking_the_provider_unhealthy():
    model, fakes, providers = build([text_response(""), text_response("")], [text_response("From p2")])
    response = await call(model)
    assert output_text(response) == "From p2"
    assert await ph.is_available(providers[0])  # flakiness, not an outage


@pytest.mark.asyncio
async def test_empty_output_everywhere_raises_all_providers_unavailable():
    model, _, _ = build([text_response(""), text_response("")])
    with pytest.raises(AllProvidersUnavailable):
        await call(model)


def test_tool_calls_and_text_are_not_empty():
    assert not fm.is_empty_output(tool_call_response("search").output)
    assert not fm.is_empty_output(text_response("hi").output)
    assert fm.is_empty_output(text_response(" \n ").output)
    assert fm.is_empty_output([])
