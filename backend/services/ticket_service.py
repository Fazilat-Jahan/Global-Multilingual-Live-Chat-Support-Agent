"""Ticket creation (spec 7.3 steps 5, 7, 8; spec 13 ticket limits).

The caller (the create_support_ticket tool guardrail, 20.3, or the widget
fallback form, 20.7) has already validated and normalized every field. This
service decides, deterministically:

1. Duplicate: if the conversation already has an OPEN / ASSIGNED /
   IN_PROGRESS ticket, return it instead of creating another.
2. Abuse limits (Redis, in-memory fallback): 2 tickets per session per 24 h,
   5 per IP per hour, 3 per customer email per 24 h.
3. One transaction: insert the ticket (status OPEN, number T-000142), write
   the `created` ticket event, and mark the conversation ESCALATED.

Emails/Slack are sent by the caller after this returns (after commit).
"""

import hashlib
import logging
import uuid
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy.ext.asyncio import AsyncSession

from backend.db import repository, staff_ticket_repository
from backend.db.connection import AsyncSessionLocal
from backend.db.models import Ticket, TicketEventType, TicketPriority
from backend.services import rate_limit_service

logger = logging.getLogger(__name__)

TICKETS_PER_SESSION_PER_DAY = 2
TICKETS_PER_IP_PER_HOUR = 5
TICKETS_PER_EMAIL_PER_DAY = 3
_DAY = 24 * 60 * 60
_HOUR = 60 * 60


class TicketOutcome(StrEnum):
    CREATED = "created"
    ALREADY_EXISTS = "already_exists"
    RATE_LIMITED = "rate_limited"


@dataclass(frozen=True)
class TicketRequest:
    session_id: str
    conversation_id: uuid.UUID | None
    customer_email: str
    issue_description: str
    summary_for_staff: str
    customer_language: str
    priority: TicketPriority = TicketPriority.NORMAL
    customer_name: str | None = None
    reason: str = "escalation"
    client_ip: str | None = None


@dataclass(frozen=True)
class TicketResult:
    outcome: TicketOutcome
    ticket: Ticket | None = None
    limit: str | None = None  # which limit tripped (logs only, never shown to the customer)

    @property
    def display_number(self) -> str | None:
        return self.ticket.display_number if self.ticket is not None else None


def _email_key(email: str) -> str:
    # Hashed: no customer email in Redis keys (CLAUDE.md §5 rule 13).
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()[:32]


async def _check_limits(request: TicketRequest) -> str | None:
    """Count this attempt against every limit; return the first one exceeded."""
    checks: list[tuple[str, str, int, int]] = [
        ("session", f"tickets_session:{request.session_id}", TICKETS_PER_SESSION_PER_DAY, _DAY),
        ("email", f"tickets_email:{_email_key(request.customer_email)}", TICKETS_PER_EMAIL_PER_DAY, _DAY),
    ]
    if request.client_ip:
        checks.append(("ip", f"tickets_ip:{request.client_ip}", TICKETS_PER_IP_PER_HOUR, _HOUR))
    for name, key, limit, window in checks:
        if not await rate_limit_service.check_and_increment(key, limit, window):
            return name
    return None


async def _write_created_event(db: AsyncSession, ticket: Ticket) -> None:
    """The `created` audit row (actor NULL = the system), inside the
    creation transaction (spec 4.2 / 11.1)."""
    await staff_ticket_repository.add_event(db, ticket.id, TicketEventType.CREATED, None, None, ticket.status.value)
    logger.info("ticket_event: created %s", ticket.display_number)


async def create_ticket(request: TicketRequest) -> TicketResult:
    if request.conversation_id is not None:
        async with AsyncSessionLocal() as db:
            existing = await repository.get_open_ticket_for_conversation(db, request.conversation_id)
        if existing is not None:
            logger.info("ticket_duplicate: conversation already has open ticket %s", existing.display_number)
            return TicketResult(TicketOutcome.ALREADY_EXISTS, existing)

    exceeded = await _check_limits(request)
    if exceeded is not None:
        logger.warning("ticket_rate_limited: limit=%s session=%s", exceeded, request.session_id)
        latest = None
        if request.conversation_id is not None:
            async with AsyncSessionLocal() as db:
                latest = await repository.get_latest_ticket_for_conversation(db, request.conversation_id)
        return TicketResult(TicketOutcome.RATE_LIMITED, latest, limit=exceeded)

    async with AsyncSessionLocal() as db, db.begin():
        ticket = await repository.insert_ticket(
            db,
            ticket_id=f"TCK-{uuid.uuid4().hex[:8].upper()}",
            conversation_id=request.conversation_id,
            customer_email=request.customer_email,
            customer_name=request.customer_name,
            customer_language=request.customer_language,
            issue_description=request.issue_description,
            summary=request.summary_for_staff,
            reason=request.reason,
            priority=request.priority,
        )
        await _write_created_event(db, ticket)
        if request.conversation_id is not None:
            await repository.set_conversation_escalated(db, request.conversation_id)
    logger.info("ticket_created: %s (priority=%s)", ticket.display_number, ticket.priority.value)
    return TicketResult(TicketOutcome.CREATED, ticket)


FALLBACK_FORM_SUMMARY = "Submitted via fallback form (AI unavailable)"


async def create_from_fallback_form(
    *, session_id: str, email: str, issue: str, language: str, client_ip: str | None
) -> TicketResult:
    """Spec 6.1.1 / 20.3: the widget's deterministic ticket form, used when
    every LLM provider is down. Same validation, limits and emails as the
    create_support_ticket tool. Raises InvalidEmail / MissingIssue."""
    from backend.config import get_settings
    from backend.guardrails.ticket_input import MissingIssue, clean_ticket_input
    from backend.services import conversation_service

    clean = await clean_ticket_input(
        customer_email=email,
        issue_description=issue,
        summary_for_staff=FALLBACK_FORM_SUMMARY,
        customer_language=language,
        check_deliverability=get_settings().email_check_deliverability,
    )
    if not clean.issue_description:
        raise MissingIssue("issue description is empty")
    conversation_id = await conversation_service.get_conversation_id(session_id)
    return await create_ticket(
        TicketRequest(
            session_id=session_id,
            conversation_id=conversation_id,
            customer_email=clean.customer_email,
            issue_description=clean.issue_description,
            summary_for_staff=clean.summary_for_staff,
            customer_language=clean.customer_language,
            priority=clean.priority,
            reason="fallback_form",
            client_ip=client_ip,
        )
    )
