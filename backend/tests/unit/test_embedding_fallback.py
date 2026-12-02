"""Chunk 19.13 (spec 6.1.1, 7.2): embedding key fallback on the SAME model,
24 h query-embedding cache, and KB_UNAVAILABLE when both keys fail."""

from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest

from backend.agents.rag import rag_agent
from backend.config import Settings
from backend.rag import embeddings, retrieval
from backend.rag.embeddings import EmbeddingUnavailableError
from backend.tools import knowledge_search


class FakeEmbeddingClient:
    def __init__(self, vector: list[float] | None = None, error: BaseException | None = None) -> None:
        self.vector = vector or [0.1, 0.2, 0.3]
        self.error = error
        self.calls: list[dict[str, Any]] = []
        self.embeddings = self

    async def create(self, model: str, input: list[str]) -> SimpleNamespace:
        self.calls.append({"model": model, "input": input})
        if self.error is not None:
            raise self.error
        return SimpleNamespace(data=[SimpleNamespace(embedding=self.vector) for _ in input])


class FakeRedis:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.ttls: dict[str, int | None] = {}

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.data[key] = value
        self.ttls[key] = ex


def quota_error() -> openai.APIStatusError:
    request = httpx.Request("POST", "https://x/embeddings")
    return openai.APIStatusError("quota exceeded", response=httpx.Response(429, request=request), body=None)


@pytest.fixture
def redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr(embeddings, "get_redis_client", lambda: fake)
    return fake


def use_clients(monkeypatch: pytest.MonkeyPatch, primary: Any, fallback: Any) -> None:
    def primary_factory() -> Any:
        if isinstance(primary, BaseException):
            raise primary
        return primary

    monkeypatch.setattr(embeddings, "get_embedding_client", primary_factory)
    monkeypatch.setattr(embeddings, "get_embedding_fallback_client", lambda: fallback)


@pytest.mark.asyncio
async def test_paid_key_failure_falls_back_to_free_key_on_the_same_model(monkeypatch, redis):
    paid = FakeEmbeddingClient(error=quota_error())
    free = FakeEmbeddingClient(vector=[9.0, 8.0])
    use_clients(monkeypatch, paid, free)

    vector = await embeddings.embed_query("What is your return policy?")

    assert vector == [9.0, 8.0]
    assert len(paid.calls) == 1 and len(free.calls) == 1
    assert paid.calls[0]["model"] == free.calls[0]["model"] == embeddings.EMBEDDING_MODEL


@pytest.mark.asyncio
async def test_missing_paid_key_uses_fallback_key(monkeypatch, redis):
    from backend.model_provider import LLMConfigError

    free = FakeEmbeddingClient(vector=[1.0])
    use_clients(monkeypatch, LLMConfigError("GEMINI_API_KEY is not set"), free)
    assert await embeddings.embed_query("hi") == [1.0]


@pytest.mark.asyncio
async def test_both_keys_failing_raises_embedding_unavailable(monkeypatch, redis):
    timeout = openai.APITimeoutError(request=httpx.Request("POST", "https://x"))
    use_clients(monkeypatch, FakeEmbeddingClient(error=quota_error()), FakeEmbeddingClient(error=timeout))
    with pytest.raises(EmbeddingUnavailableError):
        await embeddings.embed_query("hi")


@pytest.mark.asyncio
async def test_no_fallback_key_configured_and_paid_failing_is_unavailable(monkeypatch, redis):
    use_clients(monkeypatch, FakeEmbeddingClient(error=quota_error()), None)
    with pytest.raises(EmbeddingUnavailableError):
        await embeddings.embed_texts(["doc chunk"])


@pytest.mark.asyncio
async def test_cache_hit_avoids_an_api_call(monkeypatch, redis):
    paid = FakeEmbeddingClient(vector=[0.5, 0.5])
    use_clients(monkeypatch, paid, None)

    first = await embeddings.embed_query("What is your return policy?")
    second = await embeddings.embed_query("  what is your RETURN   policy? ")

    assert first == second == [0.5, 0.5]
    assert len(paid.calls) == 1
    (key,) = redis.data
    assert redis.ttls[key] == 24 * 60 * 60
    assert key == embeddings.query_cache_key("What is your return policy?")


def test_cache_key_is_sha256_of_normalized_query_and_tenant_prefixed():
    key = embeddings.query_cache_key("Hello   World")
    assert key == embeddings.query_cache_key("hello world")
    assert key.startswith(f"{embeddings.settings.tenant_id}:embcache:")
    assert len(key.rsplit(":", 1)[1]) == 64


@pytest.mark.asyncio
async def test_cache_outage_does_not_block_embedding(monkeypatch):
    from redis.exceptions import ConnectionError as RedisConnectionError

    class DownRedis:
        async def get(self, *_a: Any) -> None:
            raise RedisConnectionError("down")

        async def set(self, *_a: Any, **_k: Any) -> None:
            raise RedisConnectionError("down")

    monkeypatch.setattr(embeddings, "get_redis_client", lambda: DownRedis())
    use_clients(monkeypatch, FakeEmbeddingClient(vector=[2.0]), None)
    assert await embeddings.embed_query("hi") == [2.0]


@pytest.mark.asyncio
async def test_search_raises_kb_unavailable_when_embeddings_fail(monkeypatch):
    async def failing_embed(_query: str) -> list[float]:
        raise EmbeddingUnavailableError("both keys failed")

    monkeypatch.setattr(retrieval, "embed_query", failing_embed)
    with pytest.raises(retrieval.KnowledgeBaseUnavailableError):
        await retrieval.search("return policy")


@pytest.mark.asyncio
async def test_tool_returns_kb_unavailable_result_string(monkeypatch):
    async def unavailable(_query: str) -> list:
        raise retrieval.KnowledgeBaseUnavailableError("down")

    monkeypatch.setattr(knowledge_search, "search", unavailable)
    result = await knowledge_search.search_knowledge_base.on_invoke_tool(
        _tool_context("search_knowledge_base", '{"query": "return policy"}'), '{"query": "return policy"}'
    )
    assert result == "KB_UNAVAILABLE"


def _tool_context(name: str, arguments: str):
    from agents.tool_context import ToolContext

    from backend.guardrails.context import SupportContext

    return ToolContext(
        context=SupportContext(session_id="s"), tool_name=name, tool_call_id="call_1", tool_arguments=arguments
    )


def test_rag_agent_offers_a_ticket_on_kb_unavailable():
    instructions = " ".join(str(rag_agent.instructions).split())
    assert '"KB_UNAVAILABLE"' in instructions
    assert "support ticket" in instructions


def test_embedding_keys_config(monkeypatch: pytest.MonkeyPatch):
    for name in ("EMBEDDING_API_KEY", "EMBEDDING_FALLBACK_API_KEY", "GEMINI_API_KEY", "LLM_1_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LLM_1_API_KEY", "paid-llm-key")
    settings = Settings(_env_file=None)
    assert settings.gemini_api_key == "paid-llm-key"
    assert settings.primary_embedding_api_key == "paid-llm-key"
    monkeypatch.setenv("EMBEDDING_API_KEY", "paid-embed-key")
    monkeypatch.setenv("EMBEDDING_FALLBACK_API_KEY", "free-key")
    settings = Settings(_env_file=None)
    assert settings.primary_embedding_api_key == "paid-embed-key"
    assert settings.embedding_fallback_api_key == "free-key"
