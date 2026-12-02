"""Spec 6.1.1 alerting: tell the support team (Slack and/or email, existing
SLACK_WEBHOOK_URL / SMTP settings) when a provider's key is rejected
(401/403) or its model disappeared (404), or when traffic has been served by
a fallback provider for more than 5 minutes. At most one alert per provider
per hour (Redis SET NX EX, in-memory fallback).

Alert texts are fixed templates filled with provider names only — never
LLM-authored and never containing keys (CLAUDE.md §5 rules 6, 11, 12).
"""

import asyncio
import logging
import smtplib
import time
from email.message import EmailMessage

import httpx
from redis.exceptions import RedisError

from backend.config import get_settings
from backend.services.redis_client import get_redis_client

logger = logging.getLogger(__name__)
settings = get_settings()

ALERT_COOLDOWN_SECONDS = 60 * 60
FALLBACK_ALERT_AFTER_SECONDS = 5 * 60
_SEND_TIMEOUT_SECONDS = 10.0
_KEY_PREFIX = f"{settings.tenant_id}:llm:"
_REDIS_ERRORS = (RedisError, OSError, asyncio.TimeoutError)

_now = time.time
_memory_dedupe: dict[str, float] = {}
_memory_fallback_since: dict[str, float] = {}

TEMPLATES = {
    "auth": "LLM provider '{provider}' rejected its API key (401/403). It is disabled for 1 hour; "
    "check or replace the key. Customers are being served by the remaining providers.",
    "model_not_found": "LLM provider '{provider}' reports its model is unavailable (404). It is disabled "
    "for 1 hour; choose a current model for it.",
    "serving_from_fallback": "Customers have been served by fallback provider '{fallback}' for more than "
    "5 minutes because primary provider '{provider}' is unavailable (quota, rate limit or errors). "
    "Top up or check the primary key.",
}


def reset_memory_state() -> None:
    _memory_dedupe.clear()
    _memory_fallback_since.clear()


async def _claim_alert_slot(provider: str) -> bool:
    """True once per provider per hour."""
    key = f"{_KEY_PREFIX}alert:{provider}"
    try:
        return bool(await get_redis_client().set(key, "1", nx=True, ex=ALERT_COOLDOWN_SECONDS))
    except _REDIS_ERRORS:
        now = _now()
        if _memory_dedupe.get(key, 0.0) > now:
            return False
        _memory_dedupe[key] = now + ALERT_COOLDOWN_SECONDS
        return True


def _send_email_sync(subject: str, body: str) -> None:
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = settings.smtp_user
    message["To"] = settings.escalation_email_to or settings.smtp_user
    message.set_content(body)
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=_SEND_TIMEOUT_SECONDS) as smtp:
        smtp.starttls()
        smtp.login(settings.smtp_user, settings.smtp_password)
        smtp.send_message(message)


async def _deliver(subject: str, body: str) -> list[str]:
    channels: list[str] = []
    if settings.slack_webhook_url:
        payload = {
            "blocks": [
                {"type": "header", "text": {"type": "plain_text", "text": subject}},
                {"type": "section", "text": {"type": "mrkdwn", "text": body}},
            ]
        }
        try:
            async with httpx.AsyncClient(timeout=_SEND_TIMEOUT_SECONDS) as client:
                response = await client.post(settings.slack_webhook_url, json=payload)
                response.raise_for_status()
            channels.append("slack")
        except httpx.HTTPError:
            logger.exception("llm_alert_slack_failed")
    if settings.smtp_host and settings.smtp_user and settings.smtp_password:
        try:
            await asyncio.to_thread(_send_email_sync, subject, body)
            channels.append("email")
        except (smtplib.SMTPException, OSError):
            logger.exception("llm_alert_email_failed")
    return channels


async def send_provider_alert(reason: str, provider: str, fallback: str | None = None) -> bool:
    """Send one alert if this provider hasn't alerted in the last hour.
    Returns True if an alert was sent (or attempted) now."""
    if reason not in TEMPLATES:
        raise ValueError(f"unknown alert reason {reason!r}")
    try:
        if not await _claim_alert_slot(provider):
            logger.info("llm_alert_suppressed: %s (%s) already alerted this hour", provider, reason)
            return False
        body = TEMPLATES[reason].format(provider=provider, fallback=fallback or "")
        channels = await _deliver(f"[{settings.tenant_id}] AI provider alert: {provider}", body)
        logger.warning("llm_alert_sent: provider=%s reason=%s channels=%s", provider, reason, channels or "none")
        return True
    except Exception:
        logger.exception("llm_alert_failed: provider=%s", provider)
        return False


async def note_served(provider: str, primary: str) -> None:
    """Track how long a fallback has been serving; alert after 5 minutes.
    Served by the primary → reset the timer."""
    key = f"{_KEY_PREFIX}fallback_since:{primary}"
    now = _now()
    try:
        client = get_redis_client()
        if provider == primary:
            await client.delete(key)
            return
        await client.set(key, str(now), nx=True, ex=24 * 60 * 60)
        raw = await client.get(key)
        since = float(raw) if raw else now
    except _REDIS_ERRORS:
        if provider == primary:
            _memory_fallback_since.pop(key, None)
            return
        since = _memory_fallback_since.setdefault(key, now)
    if now - since >= FALLBACK_ALERT_AFTER_SECONDS:
        await send_provider_alert("serving_from_fallback", primary, fallback=provider)
