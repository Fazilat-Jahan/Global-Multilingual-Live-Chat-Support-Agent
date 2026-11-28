"""SMTP transport (spec 17.1, 14.1).

Any SMTP provider works via SMTP_* env vars (default Brevo,
smtp-relay.brevo.com:587 with STARTTLS). Sending runs off the event loop
(stdlib smtplib in a worker thread) with a 10 s timeout and 3 retries after
2 s / 4 s / 8 s. Callers run it in a background task after the DB commit, so
a WebSocket turn never waits on SMTP. Bodies always come from fixed
templates (backend/notifications/templates), never from the LLM.
"""

import asyncio
import logging
import smtplib
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

from backend.config import get_settings

logger = logging.getLogger(__name__)

SMTP_TIMEOUT_SECONDS = 10.0
RETRY_DELAYS_SECONDS = (2.0, 4.0, 8.0)

# Injectable for tests (no real waiting).
_sleep = asyncio.sleep


@dataclass(frozen=True)
class OutgoingEmail:
    to: list[str]
    subject: str
    body_text: str
    body_html: str | None = None
    reply_to: str | None = None
    headers: dict[str, str] = field(default_factory=dict)


def smtp_configured() -> bool:
    settings = get_settings()
    return bool(settings.smtp_host and settings.smtp_user and settings.smtp_password and _from_address())


def _from_address() -> str:
    settings = get_settings()
    return settings.email_from_address or settings.smtp_user


def build_message(email: OutgoingEmail) -> EmailMessage:
    settings = get_settings()
    message = EmailMessage()
    message["Subject"] = email.subject.replace("\r", " ").replace("\n", " ")
    message["From"] = formataddr((settings.email_from_name or settings.business_name, _from_address()))
    message["To"] = ", ".join(email.to)
    if email.reply_to:
        message["Reply-To"] = email.reply_to
    domain = _from_address().rsplit("@", 1)[-1] or None
    message["Message-ID"] = make_msgid(domain=domain)
    for name, value in email.headers.items():
        message[name] = value
    message.set_content(email.body_text)
    if email.body_html:
        message.add_alternative(email.body_html, subtype="html")
    return message


def _send_sync(message: EmailMessage) -> None:
    settings = get_settings()
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=SMTP_TIMEOUT_SECONDS) as smtp:
        smtp.ehlo()
        if smtp.has_extn("starttls"):
            smtp.starttls()
            smtp.ehlo()
        elif settings.smtp_port == 587:
            raise smtplib.SMTPException("server does not offer STARTTLS on port 587")
        if settings.smtp_user and settings.smtp_password:
            smtp.login(settings.smtp_user, settings.smtp_password)
        smtp.send_message(message)


async def send_email(email: OutgoingEmail, *, label: str) -> bool:
    """Send with retries. Returns True when delivered to the SMTP server,
    False when SMTP isn't configured or every attempt failed. Never raises;
    never logs addresses or bodies (only `label`, e.g. the ticket number)."""
    if not smtp_configured():
        logger.info("email_skipped: SMTP not configured (%s)", label)
        return False
    if not email.to:
        logger.warning("email_skipped: no recipient (%s)", label)
        return False
    message = build_message(email)
    attempts = len(RETRY_DELAYS_SECONDS) + 1
    for attempt in range(1, attempts + 1):
        try:
            await asyncio.to_thread(_send_sync, message)
            logger.info("email_sent: %s (attempt %d)", label, attempt)
            return True
        except (smtplib.SMTPException, OSError) as exc:
            logger.warning("email_attempt_failed: %s attempt %d/%d (%s)", label, attempt, attempts, type(exc).__name__)
            if attempt < attempts:
                await _sleep(RETRY_DELAYS_SECONDS[attempt - 1])
    logger.error("email_failed: %s after %d attempts", label, attempts)
    return False
