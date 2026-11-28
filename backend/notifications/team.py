"""Team notification for a new ticket (spec 17.3): an email to
ESCALATION_EMAIL_TO (comma-separated) and a Slack Block Kit message to
SLACK_WEBHOOK_URL, both with ticket number, priority, customer language,
staff summary, customer email and a dashboard deep link
`${DASHBOARD_URL}/dashboard/tickets/<id>`.

Per-channel status is stored on the ticket (team_email_status,
team_slack_status; NULL = not configured). Only channels that are not yet
SENT are attempted, so the reconciliation task resends just what failed.
Overall team_notification_status is SENT when every configured channel
delivered, else FAILED (and notification_retry_count goes up).
"""

import asyncio
import logging
from dataclasses import dataclass

import httpx

from backend.config import get_settings
from backend.db import repository
from backend.db.connection import AsyncSessionLocal
from backend.db.models import DeliveryStatus, Ticket
from backend.notifications.email import RETRY_DELAYS_SECONDS, OutgoingEmail, send_email
from backend.notifications.templates import render

logger = logging.getLogger(__name__)

TEMPLATE = "team_ticket_notification"
SLACK_TIMEOUT_SECONDS = 10.0
MAX_RECONCILIATION_RETRIES = 3

_sleep = asyncio.sleep


@dataclass(frozen=True)
class TeamNotificationResult:
    email: DeliveryStatus | None
    slack: DeliveryStatus | None
    overall: DeliveryStatus


def dashboard_link(ticket: Ticket) -> str:
    base = get_settings().dashboard_url.rstrip("/")
    return f"{base}/dashboard/tickets/{ticket.id}"


def team_recipients() -> list[str]:
    raw = get_settings().escalation_email_to
    return [address.strip() for address in raw.split(",") if address.strip()]


def _values(ticket: Ticket) -> dict[str, str]:
    return {
        "business_name": get_settings().business_name,
        "ticket_number": ticket.display_number,
        "priority": ticket.priority.value,
        "customer_language": ticket.customer_language,
        "customer_email": ticket.customer_email or "n/a",
        "customer_name": ticket.customer_name or "—",
        "summary": ticket.summary,
        "issue": (ticket.issue_description or "")[:1000],
        "dashboard_link": dashboard_link(ticket),
    }


def build_team_email(ticket: Ticket) -> OutgoingEmail:
    rendered = render(TEMPLATE, "en", _values(ticket))
    return OutgoingEmail(
        to=team_recipients(),
        subject=rendered.subject,
        body_text=rendered.body_text,
        body_html=rendered.body_html,
        # Staff can reply straight to the customer from their mail client.
        reply_to=ticket.customer_email or None,
    )


def slack_payload(ticket: Ticket) -> dict:
    values = _values(ticket)

    def plain(text: str) -> str:
        # Block Kit mrkdwn: neutralize control characters/mentions in user-supplied text.
        return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    return {
        "text": f"New support ticket {values['ticket_number']} ({values['priority']})",
        "blocks": [
            {"type": "header", "text": {"type": "plain_text", "text": f"New support ticket {values['ticket_number']}"}},
            {
                "type": "section",
                "fields": [
                    {"type": "mrkdwn", "text": f"*Priority:*\n{values['priority']}"},
                    {"type": "mrkdwn", "text": f"*Language:*\n{values['customer_language']}"},
                    {"type": "mrkdwn", "text": f"*Customer email:*\n{plain(values['customer_email'])}"},
                    {"type": "mrkdwn", "text": f"*Customer name:*\n{plain(values['customer_name'])}"},
                ],
            },
            {"type": "section", "text": {"type": "mrkdwn", "text": f"*Summary:*\n{plain(values['summary'])}"}},
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Open in dashboard"},
                        "url": values["dashboard_link"],
                    }
                ],
            },
        ],
    }


async def send_slack(ticket: Ticket) -> bool:
    url = get_settings().slack_webhook_url
    if not url:
        return False
    payload = slack_payload(ticket)
    attempts = len(RETRY_DELAYS_SECONDS) + 1
    for attempt in range(1, attempts + 1):
        try:
            async with httpx.AsyncClient(timeout=SLACK_TIMEOUT_SECONDS) as client:
                response = await client.post(url, json=payload)
                response.raise_for_status()
            logger.info("slack_sent: %s (attempt %d)", ticket.display_number, attempt)
            return True
        except httpx.HTTPError as exc:
            logger.warning(
                "slack_attempt_failed: %s attempt %d (%s)", ticket.display_number, attempt, type(exc).__name__
            )
            if attempt < attempts:
                await _sleep(RETRY_DELAYS_SECONDS[attempt - 1])
    return False


async def notify_team(ticket: Ticket, *, count_retry: bool = True) -> TeamNotificationResult:
    """Never raises. Attempts every configured channel that isn't SENT yet.
    count_retry=False lets the reconciliation pass count one retry per
    ticket across team + customer emails."""
    email_status = ticket.team_email_status
    slack_status = ticket.team_slack_status
    try:
        email_configured = bool(team_recipients())
        slack_configured = bool(get_settings().slack_webhook_url)
        pending: list[tuple[str, asyncio.Task[bool]]] = []
        if email_configured and email_status != DeliveryStatus.SENT:
            email = build_team_email(ticket)
            pending.append(("email", asyncio.create_task(send_email(email, label=ticket.display_number))))
        if slack_configured and slack_status != DeliveryStatus.SENT:
            pending.append(("slack", asyncio.create_task(send_slack(ticket))))
        for channel, task in pending:
            status = DeliveryStatus.SENT if await task else DeliveryStatus.FAILED
            if channel == "email":
                email_status = status
            else:
                slack_status = status
        if not email_configured:
            email_status = None
        if not slack_configured:
            slack_status = None
    except Exception:
        logger.exception("team_notification_failed: %s", ticket.display_number)

    configured = [s for s in (email_status, slack_status) if s is not None]
    all_sent = bool(configured) and all(s == DeliveryStatus.SENT for s in configured)
    overall = DeliveryStatus.SENT if all_sent else DeliveryStatus.FAILED
    if not configured:
        logger.warning(
            "team_notification_unconfigured: %s (no ESCALATION_EMAIL_TO / SLACK_WEBHOOK_URL)", ticket.display_number
        )
    try:
        async with AsyncSessionLocal() as db:
            await repository.update_team_notification(
                db,
                ticket.id,
                email_status=email_status,
                slack_status=slack_status,
                overall=overall,
                increment_retry=count_retry and overall == DeliveryStatus.FAILED,
            )
    except Exception:
        logger.exception("team_notification_status_update_failed: %s", ticket.display_number)
    return TeamNotificationResult(email=email_status, slack=slack_status, overall=overall)
