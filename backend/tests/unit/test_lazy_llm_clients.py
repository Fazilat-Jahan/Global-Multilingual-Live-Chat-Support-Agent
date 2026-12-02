"""Chunk 19.0 / CLAUDE.md G17: importing backend modules must never need an
LLM key, and the client factories raise LLMConfigError only when called.

The import checks run in a fresh interpreter so already-imported modules in
this test process (built with whatever key the dev .env holds) can't mask an
import-time client construction.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from backend import model_provider
from backend.config import get_settings

REPO_ROOT = Path(__file__).resolve().parents[3]


def _env_without_llm_keys() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in {"OPENAI_API_KEY", "OPENAI_ADMIN_KEY"}}
    # An explicit empty env var overrides any value in a local .env file.
    env["GEMINI_API_KEY"] = ""
    env["ENVIRONMENT"] = "development"
    return env


@pytest.mark.parametrize("module", ["backend.model_provider", "backend.rag.ingestion", "backend.main"])
def test_import_succeeds_without_gemini_key(module: str) -> None:
    result = subprocess.run(
        [sys.executable, "-c", f"import {module}"],
        cwd=REPO_ROOT,
        env=_env_without_llm_keys(),
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr[-2000:]


def test_factories_raise_llm_config_error_when_key_missing() -> None:
    script = (
        "from backend.model_provider import LLMConfigError, get_llm_client, get_embedding_client\n"
        "for factory in (get_llm_client, get_embedding_client):\n"
        "    try:\n"
        "        factory()\n"
        "    except LLMConfigError as exc:\n"
        "        assert str(exc) == 'GEMINI_API_KEY is not set', exc\n"
        "    else:\n"
        "        raise SystemExit(f'{factory.__name__} did not raise')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=REPO_ROOT,
        env=_env_without_llm_keys(),
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr[-2000:] + result.stdout[-2000:]


@pytest.fixture
def fresh_factories():
    """Clear the cached settings and client factories before and after, so a
    monkeypatched GEMINI_API_KEY is actually read."""

    def _clear() -> None:
        get_settings.cache_clear()
        model_provider.get_llm_client.cache_clear()
        model_provider.get_embedding_client.cache_clear()

    _clear()
    yield
    _clear()


def test_factories_raise_in_process_when_key_missing(monkeypatch: pytest.MonkeyPatch, fresh_factories: None) -> None:
    """Same contract in-process (counts toward coverage)."""
    monkeypatch.setenv("GEMINI_API_KEY", "")
    with pytest.raises(model_provider.LLMConfigError, match="GEMINI_API_KEY is not set"):
        model_provider.get_llm_client()
    with pytest.raises(model_provider.LLMConfigError, match="GEMINI_API_KEY is not set"):
        model_provider.get_embedding_client()


def test_factories_build_gemini_clients_once_when_key_present(
    monkeypatch: pytest.MonkeyPatch, fresh_factories: None
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    client = model_provider.get_llm_client()
    assert client is model_provider.get_llm_client()
    assert str(client.base_url) == model_provider.GEMINI_OPENAI_BASE_URL
    assert client.api_key == "test-key"
    embed_client = model_provider.get_embedding_client()
    assert embed_client is model_provider.get_embedding_client()
    assert str(embed_client.base_url) == model_provider.GEMINI_OPENAI_BASE_URL


def test_chat_model_builds_provider_models_lazily() -> None:
    from agents import Model

    from backend.llm.fallback_model import FallbackChatModel
    from backend.llm.provider_config import ProviderChain, ProviderConfig

    calls: list[str] = []
    chain = ProviderChain(
        providers=(ProviderConfig(1, "p1", "https://x", "k", "gemini-test", "paid"),),
    )

    def loader() -> ProviderChain:
        calls.append("chain")
        return chain

    def factory(provider: ProviderConfig) -> Model:
        raise AssertionError("no provider model may be built before a request")

    model = FallbackChatModel(chain_loader=loader, model_factory=factory)
    assert calls == []
    assert model.model_name == "gemini-test"
    assert calls == ["chain"]
