"""Unit tests for the spec 20.2 startup secrets validation: refuses to start
in production with a missing GEMINI_API_KEY or a missing/too-short
SESSION_SECRET; is a no-op outside production (dev/test must never be
locked out by this).
"""

import pytest

from backend.config import SecretsValidationError, Settings, validate_required_secrets


@pytest.fixture(autouse=True)
def _no_llm_chain_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hermetic: the developer's .env (LLM_2_* etc.) must not leak in."""
    monkeypatch.setattr("backend.llm.provider_config.read_llm_env", lambda: {})


def _settings(**overrides) -> Settings:
    base = {
        "environment": "production",
        "gemini_api_key": "real-key",
        "session_secret": "x" * 32,
        "staff_jwt_secret": "y" * 32,
    }
    base.update(overrides)
    return Settings(_env_file=None, **base)


def test_passes_with_all_required_secrets_present_in_production():
    validate_required_secrets(_settings())  # must not raise


def test_raises_in_production_when_gemini_api_key_missing():
    with pytest.raises(SecretsValidationError, match="GEMINI_API_KEY"):
        validate_required_secrets(_settings(gemini_api_key=""))


def test_raises_in_production_when_session_secret_missing():
    with pytest.raises(SecretsValidationError, match="SESSION_SECRET"):
        validate_required_secrets(_settings(session_secret=""))


def test_raises_in_production_when_session_secret_too_short():
    with pytest.raises(SecretsValidationError, match="at least 32 characters"):
        validate_required_secrets(_settings(session_secret="short"))


def test_raises_in_production_when_staff_jwt_secret_missing():
    with pytest.raises(SecretsValidationError, match="STAFF_JWT_SECRET is required"):
        validate_required_secrets(_settings(staff_jwt_secret=""))


def test_raises_in_production_when_staff_jwt_secret_too_short():
    with pytest.raises(SecretsValidationError, match="STAFF_JWT_SECRET must be at least 32"):
        validate_required_secrets(_settings(staff_jwt_secret="short"))


def test_raises_in_production_when_staff_jwt_secret_reuses_session_secret():
    with pytest.raises(SecretsValidationError, match="different from SESSION_SECRET"):
        validate_required_secrets(_settings(staff_jwt_secret="x" * 32))


def test_staff_jwt_secret_never_appears_in_the_error():
    with pytest.raises(SecretsValidationError) as exc:
        validate_required_secrets(_settings(staff_jwt_secret="s3cr3t-but-short"))
    assert "s3cr3t" not in str(exc.value)


def test_is_a_noop_outside_production_even_with_everything_missing():
    settings = _settings(environment="development", gemini_api_key="", session_secret="")
    validate_required_secrets(settings)  # must not raise
