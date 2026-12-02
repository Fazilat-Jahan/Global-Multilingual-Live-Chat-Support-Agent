import logging
import os
from collections.abc import Mapping
from functools import lru_cache

from dotenv import dotenv_values
from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)


class Settings(BaseSettings):
    """Application configuration, loaded exclusively from environment variables / .env.

    Never hardcode secrets here — every field is populated from the environment.
    """

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore", populate_by_name=True)

    # LLM provider. Spec 6.1 / 22.1: MODEL_NAME is the documented name and is
    # really read from the environment (GEMINI_MODEL_NAME kept as an alias).
    # Spec 22.1: LLM_1_API_KEY is canonical for provider #1; GEMINI_API_KEY alias.
    gemini_api_key: str = Field(default="", validation_alias=AliasChoices("LLM_1_API_KEY", "GEMINI_API_KEY"))
    # Spec 6.1.1 query embeddings: paid key (default = provider #1 key), then
    # the free Gemini key — always the SAME embedding model (G11).
    embedding_api_key: str = ""
    embedding_fallback_api_key: str = ""
    gemini_model_name: str = Field(
        default="gemini-flash-latest", validation_alias=AliasChoices("MODEL_NAME", "GEMINI_MODEL_NAME")
    )
    gemini_embedding_model: str = Field(
        default="gemini-embedding-001",
        validation_alias=AliasChoices("EMBEDDING_MODEL_NAME", "GEMINI_EMBEDDING_MODEL"),
    )

    # App. Spec 22.1: ENVIRONMENT is canonical (development / staging /
    # production); APP_ENV is a deprecated alias for one release.
    environment: str = "development"
    app_env: str | None = Field(default=None, description="Deprecated alias for ENVIRONMENT")
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    log_level: str = "INFO"

    # PostgreSQL. The app uses the (Neon pooled) DATABASE_URL; Alembic uses
    # the direct, non-pooler DATABASE_URL_DIRECT when set (spec 6.2).
    database_url: str = "postgresql+asyncpg://support_user:support_pass@localhost:5432/support_agent"
    database_url_direct: str = ""

    # Redis
    redis_url: str = "redis://localhost:6379/0"

    # Qdrant
    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: str = ""

    # Business identity (spec 22.1): shown in emails; seeds widget settings.
    business_name: str = "Support"
    # Base URL of the staff dashboard, for deep links in team notifications.
    dashboard_url: str = ""

    # Email (spec 17.1): SMTP, Brevo by default (STARTTLS on 587).
    smtp_host: str = "smtp-relay.brevo.com"
    smtp_port: int = 587
    email_from_address: str = ""
    email_from_name: str = ""
    smtp_user: str = ""
    smtp_password: str = ""
    escalation_email_to: str = ""
    # Spec 7.3 / 17: the client's real support inbox (Reply-To on customer
    # emails; offered in chat after 2 invalid email attempts).
    support_reply_to: str = ""
    # Spec 7.3: validate the customer's email domain via DNS (MX/A lookup).
    email_check_deliverability: bool = True
    slack_webhook_url: str = ""

    # Rate limiting (Redis-backed fixed window; Phase 8, spec 13.1)
    rate_limit_per_session_per_minute: int = 20
    rate_limit_per_session_per_hour: int = 200
    rate_limit_per_ip_per_minute: int = 60
    rate_limit_llm_calls_per_minute_global: int = 100
    rate_limit_ws_connections_per_ip: int = 5
    rate_limit_enabled: bool = True

    # Spec 22.1: max open WebSocket connections per process; the handler
    # closes extra connections with code 1013 ("try again later").
    max_concurrent_ws: int = 1000

    # Data retention (Phase 8, spec 16.1)
    retention_messages_days: int = 90
    retention_tickets_days: int = 365
    retention_audit_days: int = 365

    # Light tenant isolation (Phase 8) — a single-value discriminator tagged
    # onto Qdrant points and DB rows, so a shared DB/Qdrant instance later
    # serving multiple clients can't cross-contaminate their data. Not a
    # full tenant-management system (out of scope for this MVP).
    tenant_id: str = "default"

    # Admin API key (Phase 16, spec 18.2) — protects the re-ingestion
    # endpoint. If empty, admin endpoints return 403. Set via env var in
    # production; the dev default allows local testing with any value.
    admin_api_key: str = ""

    # WebSocket session tokens (spec 12.1) — HMAC-SHA256 secret signing the
    # anonymous session token issued by POST /api/sessions/create. Empty
    # default matches the rest of this file's local-dev-friendly pattern;
    # production must set a real value (min 32 chars, e.g. `openssl rand
    # -hex 32`, per spec 20.2 — startup validation of that is Phase 8 scope).
    session_secret: str = ""

    # Staff dashboard auth (spec 4, 4.2, 22.1). STAFF_JWT_SECRET signs the
    # staff session JWT (httpOnly cookie); it must be separate from
    # SESSION_SECRET and is required (>= 32 chars) in production. Empty in
    # development: backend.auth.staff_auth then uses a random per-process
    # secret, so dev sessions end on restart and nothing is forgeable.
    staff_jwt_secret: str = ""
    staff_session_ttl_hours: int = 12

    # CORS / origin allowlist (spec 12.3) — comma-separated origins (scheme +
    # host + port, no trailing slash) allowed to call the API directly and to
    # open WebSocket upgrades. The embedded widget talks to this backend from
    # the widget host's own origin inside its iframe; anything else must be
    # explicitly listed. Default matches the local dev frontend; production
    # must set this to the client website domain(s) plus the widget host.
    allowed_origins: str = "http://localhost:3000"

    @model_validator(mode="after")
    def _resolve_deprecated_aliases(self) -> "Settings":
        if "environment" not in self.model_fields_set and self.app_env:
            self.environment = self.app_env
            logger.warning(
                "config_deprecated_env_var: APP_ENV is deprecated and will be removed; set ENVIRONMENT=%s instead",
                self.app_env,
            )
        return self

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def primary_embedding_api_key(self) -> str:
        return self.embedding_api_key or self.gemini_api_key

    @property
    def migration_database_url(self) -> str:
        """URL Alembic connects with: DATABASE_URL_DIRECT, else DATABASE_URL."""
        return self.database_url_direct or self.database_url

    @property
    def allowed_origin_list(self) -> list[str]:
        """ALLOWED_ORIGINS parsed into a clean list (spec 12.3)."""
        return [origin.strip() for origin in self.allowed_origins.split(",") if origin.strip()]

    @property
    def qdrant_collection_name(self) -> str:
        """Phase 17 (spec 20.3): per-tenant Qdrant collection name."""
        return f"{self.tenant_id}_knowledge_base"

    @property
    def tenant_key_prefix(self) -> str:
        """Phase 17 (spec 20.3): tenant-scoped prefix for all Redis keys."""
        return f"{self.tenant_id}:"


@lru_cache
def get_settings() -> Settings:
    return Settings()


# Prefix of the per-provider LLM chain variables (spec 6.1.1 / 22.1):
# LLM_1_NAME … LLM_5_FLAGS, plus LLM_FORCE_PROVIDER. Their number varies per
# client, so they are exposed raw here (this module is the only place that
# reads the environment) and parsed by backend.llm.provider_config.
LLM_ENV_PREFIX = "LLM_"
# Legacy single-provider names accepted as aliases for provider #1.
LLM_LEGACY_ALIASES = ("GEMINI_API_KEY", "MODEL_NAME", "GEMINI_MODEL_NAME")


def _is_llm_var(key: str) -> bool:
    return key.startswith(LLM_ENV_PREFIX) or key in LLM_LEGACY_ALIASES


def read_llm_env(env_file: str | None = ".env", environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Raw LLM_* (and legacy alias) variables: the .env file first, then the
    process environment, which wins — the same precedence as Settings."""
    values: dict[str, str] = {}
    if env_file and os.path.exists(env_file):
        values.update({k: v for k, v in dotenv_values(env_file).items() if v is not None and _is_llm_var(k)})
    source = os.environ if environ is None else environ
    values.update({k: v for k, v in source.items() if _is_llm_var(k)})
    return values


class SecretsValidationError(RuntimeError):
    """Raised by validate_required_secrets() — see its docstring."""


def validate_required_secrets(settings: Settings) -> None:
    """Spec 20.2: "API keys are validated on startup — application refuses
    to start if required secrets are missing or malformed." Called from
    backend/main.py at import time, production only.

    Scoped to `ENVIRONMENT == "production"` rather than every environment:
    every other secret in this file (GEMINI_API_KEY, SESSION_SECRET, ...)
    deliberately defaults to "" for a frictionless local-dev/test experience
    — SESSION_SECRET="" in particular is a tested Phase 6 design decision
    (WebSocket token enforcement simply doesn't engage without it), and
    enforcing "refuses to start" in that mode would break local dev and the
    test suite outright, not just make them stricter. Production is where
    spec 20.2's guarantee actually needs to hold.
    """
    if not settings.is_production:
        return

    # Imported here: provider_config imports this module.
    from backend.llm.provider_config import ProviderConfigError, load_provider_chain

    errors: list[str] = []
    try:
        load_provider_chain(settings)
    except ProviderConfigError as exc:
        errors.append(str(exc))
    if not settings.session_secret:
        errors.append("SESSION_SECRET is required in production")
    elif len(settings.session_secret) < 32:
        errors.append("SESSION_SECRET must be at least 32 characters in production (openssl rand -hex 32)")

    if not settings.staff_jwt_secret:
        errors.append("STAFF_JWT_SECRET is required in production")
    elif len(settings.staff_jwt_secret) < 32:
        errors.append("STAFF_JWT_SECRET must be at least 32 characters in production (openssl rand -hex 32)")
    elif settings.staff_jwt_secret == settings.session_secret:
        errors.append("STAFF_JWT_SECRET must be different from SESSION_SECRET")

    if errors:
        raise SecretsValidationError("Refusing to start: " + "; ".join(errors))
