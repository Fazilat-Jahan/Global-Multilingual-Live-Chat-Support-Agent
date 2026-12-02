"""Spec 6.1.1 / 15: record every LLM model call in llm_usage_daily
(per provider/model per UTC day). Never raises — usage accounting must not
break a customer's turn."""

import logging
from datetime import UTC, datetime

from backend.db import repository
from backend.db.connection import AsyncSessionLocal

logger = logging.getLogger(__name__)


async def record_llm_call(
    provider: str, model: str, *, succeeded: bool, input_tokens: int = 0, output_tokens: int = 0
) -> None:
    try:
        async with AsyncSessionLocal() as db:
            await repository.upsert_llm_usage(
                db,
                day=datetime.now(UTC).date(),
                provider=provider,
                model=model,
                succeeded=succeeded,
                input_tokens=max(int(input_tokens), 0),
                output_tokens=max(int(output_tokens), 0),
            )
    except Exception:
        logger.exception("llm_usage_record_failed: provider=%s", provider)
