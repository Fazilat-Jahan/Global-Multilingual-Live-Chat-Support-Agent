"""Customer ticket confirmation email (spec 17.2).

Sent to the ticket's validated customer_email, in customer_language (fixed
template, `en` fallback), with Reply-To SUPPORT_REPLY_TO. The customer's
issue is HTML-escaped and truncated to 500 characters. The outcome is stored
as tickets.customer_email_status (SENT / FAILED).
"""

import logging
import uuid

from backend.config import get_settings
from backend.db import repository, staff_ticket_repository
from backend.db.connection import AsyncSessionLocal
from backend.db.models import DeliveryStatus, Ticket, TicketEventType
from backend.notifications.email import OutgoingEmail, send_email
from backend.notifications.templates import RenderedEmail, render

logger = logging.getLogger(__name__)

TEMPLATE = "customer_ticket_confirmation"
MAX_ISSUE_CHARS_IN_EMAIL = 500


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def render_customer_confirmation(ticket: Ticket) -> RenderedEmail:
    return render(
        TEMPLATE,
        ticket.customer_language,
        {
            "business_name": get_settings().business_name,
            "ticket_number": ticket.display_number,
            "issue": _truncate(ticket.issue_description or ticket.summary, MAX_ISSUE_CHARS_IN_EMAIL),
        },
    )


def build_customer_confirmation(ticket: Ticket) -> OutgoingEmail:
    if not ticket.customer_email:
        raise ValueError("ticket has no customer email")
    rendered = render_customer_confirmation(ticket)
    return OutgoingEmail(
        to=[ticket.customer_email],
        subject=rendered.subject,
        body_text=rendered.body_text,
        body_html=rendered.body_html,
        reply_to=get_settings().support_reply_to or None,
    )


async def send_customer_confirmation(ticket: Ticket, *, actor_id: uuid.UUID | None = None) -> DeliveryStatus:
    """Never raises. Records the delivery status and an `email_sent` /
    `email_failed` audit row (actor = the staff member for a manual resend,
    NULL for automatic sends), and returns the status."""
    try:
        delivered = await send_email(build_customer_confirmation(ticket), label=f"confirmation {ticket.display_number}")
    except Exception:
        logger.exception("customer_confirmation_failed: %s", ticket.display_number)
        delivered = False
    status = DeliveryStatus.SENT if delivered else DeliveryStatus.FAILED
    try:
        async with AsyncSessionLocal() as db:
            await repository.set_customer_email_status(db, ticket.id, status)
            event = TicketEventType.EMAIL_SENT if delivered else TicketEventType.EMAIL_FAILED
            await staff_ticket_repository.add_event(db, ticket.id, event, actor_id, None, "customer_confirmation")
            await db.commit()
    except Exception:
        logger.exception("customer_email_status_update_failed: %s", ticket.display_number)
    return status
