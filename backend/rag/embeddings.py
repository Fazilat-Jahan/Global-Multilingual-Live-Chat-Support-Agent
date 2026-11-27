import logging

from backend.config import get_settings
from backend.model_provider import get_embedding_client

settings = get_settings()
logger = logging.getLogger(__name__)

EMBEDDING_MODEL = settings.gemini_embedding_model
EMBEDDING_DIMENSIONS = 3072

# The client is built lazily by get_embedding_client() (same Gemini
# OpenAI-compatible base_url as chat, bounded 15 s timeout, traced http
# client) so importing this module never needs GEMINI_API_KEY (CLAUDE.md G17).


async def embed_texts(texts: list[str]) -> list[list[float]]:
    """Embed a batch of texts with the multilingual embedding model.

    Used for both document ingestion and query embedding, so the source
    knowledge base and a query in a different language land in the same
    vector space (cross-lingual retrieval).
    """
    if not texts:
        return []
    logger.info("Calling Gemini embeddings API (batch_size=%d)", len(texts))
    response = await get_embedding_client().embeddings.create(model=EMBEDDING_MODEL, input=texts)
    logger.info("Gemini embeddings API call completed (batch_size=%d)", len(texts))
    return [item.embedding for item in response.data]


async def embed_query(query: str) -> list[float]:
    embeddings = await embed_texts([query])
    return embeddings[0]
