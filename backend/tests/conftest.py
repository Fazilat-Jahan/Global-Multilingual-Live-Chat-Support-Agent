"""Shared pytest fixtures/helpers for the whole backend test suite."""

import json
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from openai import RateLimitError

EVALUATION_DIR = Path(__file__).resolve().parent.parent.parent / "evaluation"


def load_cases(filename: str) -> list[dict]:
    with open(EVALUATION_DIR / filename, encoding="utf-8") as f:
        return json.load(f)


_QUOTA_REASONS = frozenset({"quota_429", "rate_limit_429"})


async def all_providers_quota_limited() -> bool:
    """True only when every configured provider is cooling because of a 429
    (quota/rate limit: external). Any other reason (400 schema error, auth,
    empty output, ...) is a real failure and must not be skipped; a Groq
    schema bug first surfaced as AllProvidersUnavailable too."""
    from backend.llm import provider_health
    from backend.model_provider import chat_model

    providers = chat_model.providers
    if not providers:
        return False
    for provider in providers:
        health = await provider_health.get_health(provider)
        if health.reason not in _QUOTA_REASONS:
            return False
    return True


@asynccontextmanager
async def skip_if_quota_exhausted():
    """Wraps a live-LLM test body: if the provider quota is exhausted
    (external, not a code defect), the test is skipped with a clear reason
    instead of reported as a failure. Covers both a raw RateLimitError and
    the fallback chain's AllProvidersUnavailable when every provider is
    cooling on a 429."""
    from backend.llm.fallback_model import AllProvidersUnavailable

    try:
        yield
    except RateLimitError as exc:
        pytest.skip(f"LLM quota exhausted (external, not a code defect): {exc}")
    except AllProvidersUnavailable:
        if await all_providers_quota_limited():
            pytest.skip("every LLM provider is cooling on a 429 quota/rate limit (external, not a code defect)")
        raise
