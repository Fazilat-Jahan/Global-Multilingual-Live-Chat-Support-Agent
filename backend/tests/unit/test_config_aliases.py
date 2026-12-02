"""Chunk 19.5 config fixes (spec 6.1, 6.2, 22.1): ENVIRONMENT canonical with
an APP_ENV deprecated alias, MODEL_NAME really read from the environment,
DATABASE_URL_DIRECT used by Alembic, and exactly one migration invocation in
the production deploy config."""

import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

from backend.config import SecretsValidationError, Settings, validate_required_secrets

REPO_ROOT = Path(__file__).resolve().parents[3]

_CONFIG_ENV_VARS = (
    "ENVIRONMENT",
    "APP_ENV",
    "MODEL_NAME",
    "GEMINI_MODEL_NAME",
    "EMBEDDING_MODEL_NAME",
    "GEMINI_EMBEDDING_MODEL",
    "DATABASE_URL",
    "DATABASE_URL_DIRECT",
)


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in _CONFIG_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def _settings() -> Settings:
    return Settings(_env_file=None)


def test_environment_defaults_to_development(clean_env: pytest.MonkeyPatch) -> None:
    settings = _settings()
    assert settings.environment == "development"
    assert not settings.is_production


def test_environment_is_read_from_canonical_name(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("ENVIRONMENT", "staging")
    assert _settings().environment == "staging"


def test_app_env_alias_still_works_with_a_deprecation_warning(
    clean_env: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    clean_env.setenv("APP_ENV", "production")
    with caplog.at_level(logging.WARNING, logger="backend.config"):
        settings = _settings()
    assert settings.environment == "production"
    assert settings.is_production
    assert any("APP_ENV is deprecated" in r.getMessage() for r in caplog.records)


def test_environment_wins_over_app_env_without_warning(
    clean_env: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    clean_env.setenv("ENVIRONMENT", "production")
    clean_env.setenv("APP_ENV", "development")
    with caplog.at_level(logging.WARNING, logger="backend.config"):
        settings = _settings()
    assert settings.environment == "production"
    assert not any("APP_ENV is deprecated" in r.getMessage() for r in caplog.records)


def test_environment_production_triggers_secrets_validation(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("ENVIRONMENT", "production")
    clean_env.setenv("GEMINI_API_KEY", "")
    clean_env.setenv("SESSION_SECRET", "")
    with pytest.raises(SecretsValidationError):
        validate_required_secrets(_settings())


def test_app_env_production_still_triggers_secrets_validation(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("APP_ENV", "production")
    clean_env.setenv("GEMINI_API_KEY", "")
    clean_env.setenv("SESSION_SECRET", "")
    with pytest.raises(SecretsValidationError):
        validate_required_secrets(_settings())


def test_model_name_is_read_from_env(clean_env: pytest.MonkeyPatch) -> None:
    assert _settings().gemini_model_name == "gemini-flash-latest"
    clean_env.setenv("MODEL_NAME", "gemini-custom-model")
    assert _settings().gemini_model_name == "gemini-custom-model"


def test_gemini_model_name_alias_still_accepted(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("GEMINI_MODEL_NAME", "gemini-legacy-name")
    assert _settings().gemini_model_name == "gemini-legacy-name"


def test_embedding_model_name_env(clean_env: pytest.MonkeyPatch) -> None:
    assert _settings().gemini_embedding_model == "gemini-embedding-001"
    clean_env.setenv("EMBEDDING_MODEL_NAME", "gemini-embedding-001")
    assert _settings().gemini_embedding_model == "gemini-embedding-001"


def test_changing_model_name_changes_the_model_agents_use() -> None:
    env = {k: v for k, v in os.environ.items() if k not in _CONFIG_ENV_VARS}
    env.update({"MODEL_NAME": "gemini-from-env", "GEMINI_API_KEY": ""})
    result = subprocess.run(
        [sys.executable, "-c", "from backend.agents.triage import triage_agent; print(triage_agent.model.model_name)"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip().splitlines()[-1] == "gemini-from-env"


def test_migrations_use_direct_url_when_set(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@pooler.example/db")
    assert _settings().migration_database_url == "postgresql+asyncpg://u:p@pooler.example/db"
    clean_env.setenv("DATABASE_URL_DIRECT", "postgresql+asyncpg://u:p@direct.example/db")
    assert _settings().migration_database_url == "postgresql+asyncpg://u:p@direct.example/db"


def test_alembic_env_reads_migration_database_url() -> None:
    env_py = (REPO_ROOT / "backend/db/migrations/env.py").read_text(encoding="utf-8")
    assert 'set_main_option("sqlalchemy.url", get_settings().migration_database_url)' in env_py


def test_exactly_one_migration_invocation_in_production_deploy_config() -> None:
    deploy_files = ["Dockerfile", "Procfile", "railway.toml"]
    hits = []
    for name in deploy_files:
        for line in (REPO_ROOT / name).read_text(encoding="utf-8").splitlines():
            if "alembic upgrade" in line and not line.lstrip().startswith("#"):
                hits.append((name, line.strip()))
    assert hits == [("railway.toml", 'preDeployCommand = "cd backend && alembic upgrade head"')]
