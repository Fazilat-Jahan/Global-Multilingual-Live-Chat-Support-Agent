"""Escalation tool (spec 7.3, 8): create_support_ticket.

The LLM supplies the customer's email, issue and a staff summary; the
backend validates and normalizes everything (guardrail + ticket_input),
decides duplicates/limits (ticket_service), and sends emails from fixed
templates after commit. The LLM can't choose any recipient other than
the customer's own validated address, and never writes an email body.
Results are short structured strings, never raw exceptions.
"""

import logging
import uuid

from agents import RunContextWrapper, function_tool

from backend.guardrails.context import SupportContext
from backend.guardrails.ticket_input import InvalidEmail, clean_ticket_input
from backend.guardrails.tools import validate_ticket_input
from backend.services import escalation_service, ticket_service
from backend.services.ticket_service import TicketOutcome, TicketRequest

logger = logging.getLogger(__name__)

TICKET_CREATED = "TICKET_CREATED"
TICKET_ALREADY_EXISTS = "TICKET_ALREADY_EXISTS"
TICKET_RATE_LIMITED = "TICKET_RATE_LIMITED"
TICKET_INVALID_EMAIL = "TICKET_INVALID_EMAIL"
TICKET_MISSING_ISSUE = "TICKET_MISSING_ISSUE"
TICKET_ERROR = "TICKET_ERROR"


@function_tool(tool_input_guardrails=[validate_ticket_input])
async def create_support_ticket(
    ctx: RunContextWrapper[SupportContext],
    customer_email: str,
    issue_description: str,
    summary_for_staff: str,
    customer_language: str,
    priority: str = "normal",
    customer_name: str | None = None,
) -> str:
    """Create a support ticket so a human agent can contact the customer by email.

    Args:
        customer_email: Email address exactly as the customer typed it.
        issue_description: The customer's issue in their own words/language.
        summary_for_staff: 1–3 sentence neutral summary of the issue IN ENGLISH
            for the support team (or the configured staff language).
        customer_language: Language code of the customer, e.g. "en", "ur",
            "ur-Latn" (Roman Urdu), "ar", "es", "fr".
        priority: "low", "normal", "high", or "urgent". Use "high" for
            complaints/damaged items, "urgent" only for safety/legal issues.
        customer_name: Customer's name if they gave it, otherwise omit.
    """
    try:
        clean = await clean_ticket_input(
            customer_email=customer_email,
            issue_description=issue_description,
            summary_for_staff=summary_for_staff,
            customer_language=customer_language,
            priority=priority,
            customer_name=customer_name,
            # Deliverability (DNS) was already checked by the guardrail.
            check_deliverability=False,
        )
    except InvalidEmail:
        return TICKET_INVALID_EMAIL
    if not clean.issue_description:
        return TICKET_MISSING_ISSUE

    context = ctx.context
    try:
        result = await ticket_service.create_ticket(
            TicketRequest(
                session_id=context.session_id,
                conversation_id=uuid.UUID(context.conversation_id) if context.conversation_id else None,
                customer_email=clean.customer_email,
                issue_description=clean.issue_description,
                summary_for_staff=clean.summary_for_staff,
                customer_language=clean.customer_language,
                priority=clean.priority,
                customer_name=clean.customer_name,
                client_ip=context.client_ip,
            )
        )
    except Exception:
        logger.exception("create_support_ticket failed for session %s", context.session_id)
        return TICKET_ERROR

    if result.outcome == TicketOutcome.CREATED and result.ticket is not None:
        context.escalation_ticket_number = result.display_number
        context.escalation_customer_email = clean.customer_email
        escalation_service.schedule_ticket_notifications(result.ticket)
        return f"{TICKET_CREATED}: {result.display_number}"
    if result.outcome == TicketOutcome.ALREADY_EXISTS:
        context.escalation_ticket_number = result.display_number
        context.escalation_customer_email = result.ticket.customer_email if result.ticket else None
        return f"{TICKET_ALREADY_EXISTS}: {result.display_number}"
    return f"{TICKET_RATE_LIMITED}: {result.display_number}" if result.display_number else TICKET_RATE_LIMITED
