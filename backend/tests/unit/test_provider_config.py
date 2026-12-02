"""Chunk 19.9: LLM_1..5_* parsing, aliases for provider #1, validation, and
LLM_FORCE_PROVIDER rules (spec 6.1.1, 22.1, 22.2)."""

import logging

import pytest

from backend.config import SecretsValidationError, Settings, read_llm_env, validate_required_secrets
from backend.llm.provider_config import (
    DEFAULT_PRIMARY_MODEL,
    DEFAULT_PRIMARY_NAME,
    GEMINI_OPENAI_BASE_URL,
    ProviderConfigError,
    load_provider_chain,
    parse_provider_chain,
)

GROQ = {
    "LLM_3_NAME": "groq",
    "LLM_3_BASE_URL": "https://api.groq.com/openai/v1",
    "LLM_3_API_KEY": "gsk-secret",
    "LLM_3_MODEL": "llama-3.3-70b-versatile",
    "LLM_3_RPM": "30",
    "LLM_3_RPD": "1000",
    "LLM_3_FLAGS": "no_parallel_tools, no_strict_schema, max_output_tokens=1024, temperature=0.3",
}


def _settings(environment: str, gemini_api_key: str = "") -> Settings:
    return Settings(
        _env_file=None,
        environment=environment,
        session_secret="s" * 32,
        staff_jwt_secret="t" * 32,
        gemini_api_key=gemini_api_key,
    )


# --- parsing -----------------------------------------------------------------


def test_full_chain_is_parsed_in_numeric_order():
    env = {
        "LLM_1_API_KEY": "paid",
        "LLM_2_BASE_URL": GEMINI_OPENAI_BASE_URL,
        "LLM_2_API_KEY": "free",
        "LLM_2_MODEL": "gemini-flash-latest",
        **GROQ,
    }
    chain, errors = parse_provider_chain(env, production=True)
    assert errors == []
    assert [p.index for p in chain.providers] == [1, 2, 3]
    groq = chain.providers[2]
    assert (groq.name, groq.model, groq.tier, groq.rpm, groq.rpd) == (
        "groq",
        "llama-3.3-70b-versatile",
        "free",
        30,
        1000,
    )
    assert not groq.supports_parallel_tool_calls and not groq.supports_strict_schema
    assert groq.max_output_tokens == 1024 and groq.temperature == 0.3
    assert chain.providers[1].name == "llm-2"
    assert chain.active == chain.providers


def test_provider_one_defaults():
    chain, errors = parse_provider_chain({"LLM_1_API_KEY": "k"}, production=True)
    assert errors == []
    (primary,) = chain.providers
    assert primary.name == DEFAULT_PRIMARY_NAME
    assert primary.base_url == GEMINI_OPENAI_BASE_URL
    assert primary.model == DEFAULT_PRIMARY_MODEL
    assert primary.tier == "paid"
    assert primary.flags == frozenset() and primary.supports_temperature


def test_unconfigured_optional_providers_are_skipped():
    chain, errors = parse_provider_chain({"LLM_1_API_KEY": "k", "LLM_4_NAME": ""}, production=True)
    assert errors == [] and [p.index for p in chain.providers] == [1]


def test_api_key_is_never_in_repr():
    chain, _ = parse_provider_chain({"LLM_1_API_KEY": "super-secret-key"}, production=True)
    assert "super-secret-key" not in repr(chain)


# --- aliases -----------------------------------------------------------------


def test_gemini_api_key_and_model_name_are_aliases_for_provider_one():
    chain, errors = parse_provider_chain({"GEMINI_API_KEY": "legacy", "MODEL_NAME": "gemini-x"}, production=True)
    assert errors == []
    assert chain.providers[0].api_key == "legacy"
    assert chain.providers[0].model == "gemini-x"


def test_gemini_model_name_alias_and_canonical_precedence():
    chain, _ = parse_provider_chain({"GEMINI_API_KEY": "k", "GEMINI_MODEL_NAME": "old"}, production=True)
    assert chain.providers[0].model == "old"
    chain, _ = parse_provider_chain(
        {"GEMINI_API_KEY": "legacy", "LLM_1_API_KEY": "canonical", "MODEL_NAME": "alias", "LLM_1_MODEL": "canon"},
        production=True,
    )
    assert (chain.providers[0].api_key, chain.providers[0].model) == ("canonical", "canon")


def test_read_llm_env_takes_llm_vars_and_aliases_with_env_winning(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("LLM_2_MODEL=from-file\nGEMINI_API_KEY=file-key\nREDIS_URL=ignored\n", encoding="utf-8")
    values = read_llm_env(str(env_file), environ={"LLM_2_MODEL": "from-env", "PATH": "/bin"})
    assert values == {"LLM_2_MODEL": "from-env", "GEMINI_API_KEY": "file-key"}


# --- validation --------------------------------------------------------------


@pytest.mark.parametrize(
    "env,expected",
    [
        ({"LLM_2_NAME": "groq"}, "LLM_2_BASE_URL is required"),
        ({"LLM_2_BASE_URL": "https://x", "LLM_2_MODEL": "m"}, "LLM_2_API_KEY is required"),
        ({"LLM_2_BASE_URL": "https://x", "LLM_2_API_KEY": "k"}, "LLM_2_MODEL is required"),
        ({"LLM_2_BASE_URL": "ftp://x", "LLM_2_API_KEY": "k", "LLM_2_MODEL": "m"}, "must be an http(s) URL"),
        ({"LLM_1_TIER": "gold"}, "LLM_1_TIER must be one of"),
        ({"LLM_1_RPM": "abc"}, "LLM_1_RPM must be a positive integer"),
        ({"LLM_1_RPD": "0"}, "LLM_1_RPD must be a positive integer"),
        ({"LLM_1_FLAGS": "turbo"}, "unknown flag 'turbo'"),
        ({"LLM_1_FLAGS": "temperature=9"}, "temperature must be between 0 and 2"),
        ({"LLM_1_FLAGS": "temperature=hot"}, "temperature must be a number"),
        ({"LLM_1_FLAGS": "top_p=1"}, "unknown flag 'top_p'"),
        ({"LLM_7_MODEL": "m"}, "only LLM_1"),
    ],
)
def test_invalid_configuration_is_reported(env: dict, expected: str):
    _, errors = parse_provider_chain({"LLM_1_API_KEY": "k", **env}, production=True)
    assert any(expected in e for e in errors), errors


def test_missing_primary_key_is_an_error_in_production_only():
    _, errors = parse_provider_chain({}, production=True)
    assert any("LLM_1_API_KEY (or GEMINI_API_KEY) is required" in e for e in errors)
    chain, errors = parse_provider_chain({}, production=False)
    assert errors == [] and chain.providers[0].api_key == ""


def test_production_startup_refuses_invalid_chain():
    with pytest.raises(ProviderConfigError, match="LLM_2_API_KEY is required"):
        load_provider_chain(_settings("production"), {"LLM_1_API_KEY": "k", "LLM_2_BASE_URL": "https://x"})


def test_error_messages_never_contain_key_values():
    with pytest.raises(ProviderConfigError) as exc_info:
        load_provider_chain(_settings("production"), {"LLM_1_API_KEY": "sk-very-secret", "LLM_1_RPM": "-1"})
    assert "sk-very-secret" not in str(exc_info.value)


def test_non_production_drops_invalid_optional_provider_with_warning(caplog: pytest.LogCaptureFixture):
    with caplog.at_level(logging.WARNING, logger="backend.llm.provider_config"):
        chain = load_provider_chain(_settings("development"), {"LLM_1_API_KEY": "k", "LLM_2_NAME": "half"})
    assert [p.index for p in chain.providers] == [1]
    assert any("llm_provider_config_invalid" in r.getMessage() for r in caplog.records)


def test_validate_required_secrets_includes_provider_errors(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("backend.llm.provider_config.read_llm_env", lambda: {"LLM_2_MODEL": "m"})
    with pytest.raises(SecretsValidationError, match="LLM_2_BASE_URL is required"):
        validate_required_secrets(_settings("production", gemini_api_key="k"))


def test_validate_required_secrets_passes_with_valid_chain(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("backend.llm.provider_config.read_llm_env", lambda: {})
    validate_required_secrets(_settings("production", gemini_api_key="k"))


# --- LLM_FORCE_PROVIDER ------------------------------------------------------


def test_force_provider_restricts_chain_outside_production():
    env = {"LLM_1_API_KEY": "k", **GROQ, "LLM_FORCE_PROVIDER": "3"}
    chain, errors = parse_provider_chain(env, production=False)
    assert errors == []
    assert chain.forced_index == 3
    assert [p.index for p in chain.active] == [3]


def test_force_provider_is_refused_in_production():
    env = {"LLM_1_API_KEY": "k", **GROQ, "LLM_FORCE_PROVIDER": "3"}
    chain, errors = parse_provider_chain(env, production=True)
    assert "LLM_FORCE_PROVIDER is not allowed in production" in errors
    assert chain.forced_index is None
    with pytest.raises(ProviderConfigError, match="not allowed in production"):
        load_provider_chain(_settings("production"), env)


@pytest.mark.parametrize("value", ["2", "x", "0"])
def test_force_provider_must_name_a_configured_provider(value: str):
    _, errors = parse_provider_chain({"LLM_1_API_KEY": "k", "LLM_FORCE_PROVIDER": value}, production=False)
    assert "LLM_FORCE_PROVIDER must be the number of a configured provider" in errors
