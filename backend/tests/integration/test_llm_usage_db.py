"""Chunk 19.14b against real Postgres: llm_usage_daily upsert per
provider/model/day, tenant-scoped."""

import uuid
from datetime import UTC, datetime

import pytest

from backend.db import repository
from backend.db.connection import AsyncSessionLocal, engine
from backend.services import llm_usage_service


@pytest.fixture(autouse=True)
async def _dispose_engine_after():
    yield
    await engine.dispose()


@pytest.mark.asyncio
async def test_usage_is_upserted_per_provider_and_model():
    provider = f"test-{uuid.uuid4().hex[:8]}"
    await llm_usage_service.record_llm_call(provider, "m1", succeeded=True, input_tokens=10, output_tokens=4)
    await llm_usage_service.record_llm_call(provider, "m1", succeeded=True, input_tokens=5, output_tokens=1)
    await llm_usage_service.record_llm_call(provider, "m1", succeeded=False)
    await llm_usage_service.record_llm_call(provider, "m2", succeeded=True, input_tokens=1, output_tokens=1)

    async with AsyncSessionLocal() as db:
        rows = [r for r in await repository.list_llm_usage(db, datetime.now(UTC).date()) if r.provider == provider]

    by_model = {r.model: r for r in rows}
    assert set(by_model) == {"m1", "m2"}
    m1 = by_model["m1"]
    assert (m1.requests, m1.failures, m1.input_tokens, m1.output_tokens) == (3, 1, 15, 5)
    assert by_model["m2"].requests == 1


@pytest.mark.asyncio
async def test_usage_recording_never_raises(monkeypatch: pytest.MonkeyPatch):
    async def broken(*_a, **_k):
        raise RuntimeError("db down")

    monkeypatch.setattr(repository, "upsert_llm_usage", broken)
    await llm_usage_service.record_llm_call("p", "m", succeeded=True)
