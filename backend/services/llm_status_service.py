"""Provider chain status for the dashboard (spec 6.1.1, 18.2
`GET /api/staff/llm/status`): name, model, tier, state, today's requests.
Never base URLs or keys (spec 22.2)."""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db import repository
from backend.llm import provider_health
from backend.llm.provider_config import ProviderConfig, ProviderConfigError
from backend.model_provider import chat_model

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProviderStatus:
    position: int
    name: str
    model: str
    tier: str
    state: str
    reason: str | None
    available_again_at: datetime | None
    requests_today: int
    failures_today: int


def _providers() -> tuple[ProviderConfig, ...]:
    try:
        return chat_model.providers
    except ProviderConfigError:  # an invalid chain in development must not break the dashboard
        logger.exception("llm_status_chain_unavailable")
        return ()


async def chain_status(db: AsyncSession) -> list[ProviderStatus]:
    today = datetime.now(UTC).date()
    usage: dict[tuple[str, str], tuple[int, int]] = {}
    try:
        for row in await repository.list_llm_usage(db, today):
            usage[(row.provider, row.model)] = (row.requests, row.failures)
    except SQLAlchemyError:
        logger.exception("llm_status_usage_unavailable")
    statuses: list[ProviderStatus] = []
    for position, provider in enumerate(_providers(), start=1):
        health = await provider_health.get_health(provider)
        healthy = await provider_health.is_healthy_now(provider)
        requests, failures = usage.get((provider.name, provider.model), (0, 0))
        statuses.append(
            ProviderStatus(
                position=position,
                name=provider.name,
                model=provider.model,
                tier=provider.tier,
                state="ok" if healthy else health.state.value,
                reason=None if healthy else (health.reason or None),
                available_again_at=None if healthy else datetime.fromtimestamp(health.until, UTC),
                requests_today=requests,
                failures_today=failures,
            )
        )
    return statuses
