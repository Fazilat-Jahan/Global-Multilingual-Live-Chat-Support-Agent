"""LLM provider chain configuration (spec 6.1.1, 22.1, 22.2).

Providers are configured per client with LLM_1_* … LLM_5_* variables:
NAME, BASE_URL, API_KEY, MODEL, TIER, RPM, RPD, FLAGS. The number order is
the fallback order. Provider #1 defaults to Gemini's OpenAI-compatible
endpoint and accepts the legacy GEMINI_API_KEY / MODEL_NAME (or
GEMINI_MODEL_NAME) as aliases. LLM_FORCE_PROVIDER=<n> (test/staging only)
restricts the chain to one provider and is refused in production.

In production every problem is a startup error (spec 22.2). Elsewhere an
incomplete optional provider is dropped with a WARNING so local dev keeps
working.
"""

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from backend.config import Settings, read_llm_env

logger = logging.getLogger(__name__)

MAX_PROVIDERS = 5
GEMINI_OPENAI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
DEFAULT_PRIMARY_NAME = "gemini-paid"
DEFAULT_PRIMARY_MODEL = "gemini-flash-latest"
VALID_TIERS = ("paid", "free")

# FLAGS (comma-separated): boolean switches, plus key=value overrides.
BOOLEAN_FLAGS = frozenset({"no_parallel_tools", "no_strict_schema", "no_temperature"})
VALUE_FLAGS = frozenset({"max_output_tokens", "temperature"})

_PROVIDER_VAR = re.compile(r"^LLM_(\d+)_")
_FIELDS = ("NAME", "BASE_URL", "API_KEY", "MODEL", "TIER", "RPM", "RPD", "FLAGS")


class ProviderConfigError(ValueError):
    """Invalid LLM provider configuration. Messages never contain key values."""


@dataclass(frozen=True)
class ProviderConfig:
    index: int
    name: str
    base_url: str
    api_key: str = field(repr=False)
    model: str
    tier: str
    rpm: int | None = None
    rpd: int | None = None
    flags: frozenset[str] = frozenset()
    max_output_tokens: int | None = None
    temperature: float | None = None

    @property
    def supports_parallel_tool_calls(self) -> bool:
        return "no_parallel_tools" not in self.flags

    @property
    def supports_strict_schema(self) -> bool:
        return "no_strict_schema" not in self.flags

    @property
    def supports_temperature(self) -> bool:
        return "no_temperature" not in self.flags


@dataclass(frozen=True)
class ProviderChain:
    providers: tuple[ProviderConfig, ...]
    forced_index: int | None = None

    @property
    def active(self) -> tuple[ProviderConfig, ...]:
        """Providers in fallback order, or only the forced one."""
        if self.forced_index is None:
            return self.providers
        return tuple(p for p in self.providers if p.index == self.forced_index)


def _get(env: Mapping[str, str], key: str) -> str:
    return (env.get(key) or "").strip()


def _parse_positive_int(raw: str, label: str, errors: list[str]) -> int | None:
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        errors.append(f"{label} must be a positive integer")
        return None
    if value <= 0:
        errors.append(f"{label} must be a positive integer")
        return None
    return value


def _parse_flags(raw: str, label: str, errors: list[str]) -> tuple[frozenset[str], int | None, float | None]:
    flags: set[str] = set()
    max_output_tokens: int | None = None
    temperature: float | None = None
    for item in (part.strip() for part in raw.split(",")):
        if not item:
            continue
        if "=" in item:
            key, _, value = (s.strip() for s in item.partition("="))
            if key == "max_output_tokens":
                max_output_tokens = _parse_positive_int(value, f"{label} max_output_tokens", errors)
            elif key == "temperature":
                try:
                    temperature = float(value)
                except ValueError:
                    errors.append(f"{label} temperature must be a number")
                    continue
                if not 0.0 <= temperature <= 2.0:
                    errors.append(f"{label} temperature must be between 0 and 2")
                    temperature = None
            else:
                errors.append(f"{label} has unknown flag {key!r}")
            continue
        if item not in BOOLEAN_FLAGS:
            errors.append(f"{label} has unknown flag {item!r}")
            continue
        flags.add(item)
    return frozenset(flags), max_output_tokens, temperature


def _parse_provider(env: Mapping[str, str], n: int, errors: list[str], production: bool) -> ProviderConfig | None:
    prefix = f"LLM_{n}_"
    values = {f: _get(env, prefix + f) for f in _FIELDS}
    if n == 1:
        values["NAME"] = values["NAME"] or DEFAULT_PRIMARY_NAME
        values["BASE_URL"] = values["BASE_URL"] or GEMINI_OPENAI_BASE_URL
        values["API_KEY"] = values["API_KEY"] or _get(env, "GEMINI_API_KEY")
        values["MODEL"] = (
            values["MODEL"] or _get(env, "MODEL_NAME") or _get(env, "GEMINI_MODEL_NAME") or DEFAULT_PRIMARY_MODEL
        )
        values["TIER"] = values["TIER"] or "paid"
    elif not any(values.values()):
        return None  # provider n not configured
    else:
        values["NAME"] = values["NAME"] or f"llm-{n}"
        values["TIER"] = values["TIER"] or "free"

    provider_errors: list[str] = []
    for required in ("BASE_URL", "API_KEY", "MODEL"):
        if required == "API_KEY" and n == 1 and not production:
            continue  # dev/test without a key: the client raises LLMConfigError on first use
        if not values[required]:
            hint = " (or GEMINI_API_KEY)" if n == 1 and required == "API_KEY" else ""
            provider_errors.append(f"{prefix}{required}{hint} is required")
    if values["BASE_URL"] and not values["BASE_URL"].startswith(("https://", "http://")):
        provider_errors.append(f"{prefix}BASE_URL must be an http(s) URL")
    tier = values["TIER"].lower()
    if tier not in VALID_TIERS:
        provider_errors.append(f"{prefix}TIER must be one of {', '.join(VALID_TIERS)}")
    rpm = _parse_positive_int(values["RPM"], f"{prefix}RPM", provider_errors)
    rpd = _parse_positive_int(values["RPD"], f"{prefix}RPD", provider_errors)
    flags, max_output_tokens, temperature = _parse_flags(values["FLAGS"], f"{prefix}FLAGS", provider_errors)

    if provider_errors:
        errors.extend(provider_errors)
        return None
    return ProviderConfig(
        index=n,
        name=values["NAME"],
        base_url=values["BASE_URL"],
        api_key=values["API_KEY"],
        model=values["MODEL"],
        tier=tier,
        rpm=rpm,
        rpd=rpd,
        flags=flags,
        max_output_tokens=max_output_tokens,
        temperature=temperature,
    )


def parse_provider_chain(env: Mapping[str, str], *, production: bool) -> tuple[ProviderChain, list[str]]:
    """Parse the chain. Returns (chain, errors); never raises."""
    errors: list[str] = []
    providers = [
        p for n in range(1, MAX_PROVIDERS + 1) if (p := _parse_provider(env, n, errors, production)) is not None
    ]
    for key in env:
        match = _PROVIDER_VAR.match(key)
        if match and not 1 <= int(match.group(1)) <= MAX_PROVIDERS:
            errors.append(f"{key}: only LLM_1 … LLM_{MAX_PROVIDERS} are supported")

    forced_index: int | None = None
    forced_raw = _get(env, "LLM_FORCE_PROVIDER")
    if forced_raw:
        if production:
            errors.append("LLM_FORCE_PROVIDER is not allowed in production")
        elif not forced_raw.isdigit() or int(forced_raw) not in {p.index for p in providers}:
            errors.append("LLM_FORCE_PROVIDER must be the number of a configured provider")
        else:
            forced_index = int(forced_raw)
    return ProviderChain(providers=tuple(providers), forced_index=forced_index), errors


def load_provider_chain(settings: Settings, env: Mapping[str, str] | None = None) -> ProviderChain:
    """The configured chain. Production: any error raises ProviderConfigError
    (startup refuses). Elsewhere: invalid optional providers are dropped and
    logged; a missing provider-#1 key is tolerated (the LLM client raises
    LLMConfigError only when a call is actually made)."""
    raw = dict(read_llm_env() if env is None else env)
    if env is None:
        # Provider-#1 aliases as already resolved by Settings (.env + env).
        raw["GEMINI_API_KEY"] = settings.gemini_api_key
        raw["MODEL_NAME"] = settings.gemini_model_name
    chain, errors = parse_provider_chain(raw, production=settings.is_production)
    if errors and settings.is_production:
        raise ProviderConfigError("Invalid LLM provider configuration: " + "; ".join(errors))
    for error in errors:
        logger.warning("llm_provider_config_invalid: %s", error)
    return chain
