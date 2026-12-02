"""Embeddings (spec 6.1.1, G11).

Always the same model (`EMBEDDING_MODEL_NAME`, default gemini-embedding-001,
3072 dims): vectors from different models live in different spaces, so the
only fallback is the SAME model on another key — the paid key first
(EMBEDDING_API_KEY, else the provider-#1 / GEMINI_API_KEY key), then
EMBEDDING_FALLBACK_API_KEY. If both fail, EmbeddingUnavailableError.

Query embeddings are cached in Redis for 24 h under the SHA-256 of the
normalized query, which also saves quota. Clients are built lazily, so
importing this module never needs a key (G17).
"""

import hashlib
import json
import logging

import httpx
import openai
from redis.exceptions import RedisError

from backend.config import get_settings
from backend.model_provider import LLMConfigError, get_embedding_client, get_embedding_fallback_client
from backend.services.redis_client import get_redis_client

settings = get_settings()
logger = logging.getLogger(__name__)

EMBEDDING_MODEL = settings.gemini_embedding_model
EMBEDDING_DIMENSIONS = 3072
QUERY_CACHE_TTL_SECONDS = 24 * 60 * 60
_CACHE_PREFIX = f"{settings.tenant_id}:embcache:"

_EMBEDDING_ERRORS = (
    openai.APIStatusError,
    openai.APITimeoutError,
    openai.APIConnectionError,
    httpx.TimeoutException,
    LLMConfigError,
)


class EmbeddingUnavailableError(RuntimeError):
    """Neither embedding key could produce vectors."""


async def _embed_with(client_kind: str, texts: list[str]) -> list[list[float]]:
    client = get_embedding_client() if client_kind == "primary" else get_embedding_fallback_client()
    if client is None:
        raise LLMConfigError("EMBEDDING_FALLBACK_API_KEY is not set")
    logger.info("Calling embeddings API (key=%s, batch_size=%d)", client_kind, len(texts))
    response = await client.embeddings.create(model=EMBEDDING_MODEL, input=texts)
    logger.info("Embeddings API call completed (key=%s, batch_size=%d)", client_kind, len(texts))
    return [item.embedding for item in response.data]


async def embed_texts(texts: list[str]) -> list[list[float]]:
    """Embed a batch with the multilingual embedding model (documents and
    queries share one vector space → cross-lingual retrieval). Paid key
    first, then the same model on the fallback key."""
    if not texts:
        return []
    try:
        return await _embed_with("primary", texts)
    except _EMBEDDING_ERRORS as primary_error:
        logger.warning("embedding_primary_failed: %s; trying fallback key", type(primary_error).__name__)
        try:
            return await _embed_with("fallback", texts)
        except _EMBEDDING_ERRORS as fallback_error:
            logger.error(
                "embedding_unavailable: primary=%s fallback=%s",
                type(primary_error).__name__,
                type(fallback_error).__name__,
            )
            raise EmbeddingUnavailableError("no embedding key could embed the input") from fallback_error


def normalize_query(query: str) -> str:
    return " ".join(query.lower().split())


def query_cache_key(query: str) -> str:
    digest = hashlib.sha256(f"{EMBEDDING_MODEL}\n{normalize_query(query)}".encode()).hexdigest()
    return f"{_CACHE_PREFIX}{digest}"


async def _cache_get(key: str) -> list[float] | None:
    try:
        raw = await get_redis_client().get(key)
    except (RedisError, OSError) as exc:
        logger.warning("embedding_cache_unavailable: %s", type(exc).__name__)
        return None
    if not raw:
        return None
    return [float(v) for v in json.loads(raw)]


async def _cache_set(key: str, vector: list[float]) -> None:
    try:
        await get_redis_client().set(key, json.dumps(vector), ex=QUERY_CACHE_TTL_SECONDS)
    except (RedisError, OSError) as exc:
        logger.warning("embedding_cache_unavailable: %s", type(exc).__name__)


async def embed_query(query: str) -> list[float]:
    key = query_cache_key(query)
    cached = await _cache_get(key)
    if cached is not None:
        logger.info("embedding_cache_hit")
        return cached
    vector = (await embed_texts([query]))[0]
    await _cache_set(key, vector)
    return vector
