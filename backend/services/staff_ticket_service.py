"""Staff ticket work (spec 4.2, 18.2): list, detail, update (status /
priority / assignee), internal notes, resend the customer confirmation, and
erase a customer's personal data. Every change writes a `ticket_events`
audit row in the same transaction (who, what, when).

Status rules:
- Assigning an OPEN ticket moves it to ASSIGNED; unassigning an ASSIGNED
  ticket moves it back to OPEN (unless the same request sets a status).
- RESOLVED sets resolved_at; leaving RESOLVED/CLOSED clears it.
- RESOLVED/CLOSED are mirrored onto the conversation; reopening a ticket
  puts the conversation back to ESCALATED.
"""

import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from backend.db import staff_repository, staff_ticket_repository
from backend.db.models import (
    ConversationStatus,
    Message,
    Ticket,
    TicketEvent,
    TicketEventType,
    TicketNote,
    TicketPriority,
    TicketStatus,
)
from backend.db.staff_ticket_repository import TicketFilters

logger = logging.getLogger(__name__)

MAX_NOTE_CHARS = 5000
_CLOSED_STATES = frozenset({TicketStatus.RESOLVED, TicketStatus.CLOSED})
_CONVERSATION_FOR = {TicketStatus.RESOLVED: ConversationStatus.RESOLVED, TicketStatus.CLOSED: ConversationStatus.CLOSED}


@asynccontextmanager
async def _transaction(db: AsyncSession) -> AsyncIterator[None]:
    """Commit on success, roll back on any error. Works whether or not the
    request session already began a transaction (require_staff reads the
    staff user on the same session), unlike `db.begin()`."""
    try:
        yield
    except BaseException:
        await db.rollback()
        raise
    await db.commit()


class TicketNotFound(Exception):
    pass


class InvalidAssignee(Exception):
    pass


class NoCustomerEmail(Exception):
    pass


class EmptyNote(Exception):
    pass


@dataclass(frozen=True)
class TicketPage:
    items: list[Ticket]
    total: int
    assignee_names: dict[uuid.UUID, str]


@dataclass(frozen=True)
class TicketDetail:
    ticket: Ticket
    assignee_name: str | None
    transcript: list[Message]
    notes: list[tuple[TicketNote, str | None]]
    events: list[tuple[TicketEvent, str | None]]


@dataclass
class TicketChanges:
    status: TicketStatus | None = None
    priority: TicketPriority | None = None
    # assign=False leaves the assignee as is; with assign=True,
    # assigned_to=None unassigns and a staff id assigns.
    assign: bool = False
    assigned_to: uuid.UUID | None = None


async def list_tickets(db: AsyncSession, filters: TicketFilters, sort: str, page: int, page_size: int) -> TicketPage:
    items, total = await staff_ticket_repository.list_tickets_page(db, filters, sort, (page - 1) * page_size, page_size)
    names = await staff_ticket_repository.staff_names(db, {t.assigned_to for t in items if t.assigned_to})
    return TicketPage(items, total, names)


async def get_detail(db: AsyncSession, ticket_uuid: uuid.UUID) -> TicketDetail:
    ticket = await staff_ticket_repository.get_ticket(db, ticket_uuid)
    if ticket is None:
        raise TicketNotFound()
    transcript = (
        await staff_ticket_repository.list_transcript(db, ticket.conversation_id) if ticket.conversation_id else []
    )
    names = await staff_ticket_repository.staff_names(db, {ticket.assigned_to} if ticket.assigned_to else set())
    return TicketDetail(
        ticket=ticket,
        assignee_name=names.get(ticket.assigned_to) if ticket.assigned_to else None,
        transcript=transcript,
        notes=await staff_ticket_repository.list_notes(db, ticket_uuid),
        events=await staff_ticket_repository.list_events(db, ticket_uuid),
    )


def _value(item: object) -> str | None:
    if item is None:
        return None
    return str(getattr(item, "value", item))


async def update_ticket(
    db: AsyncSession, ticket_uuid: uuid.UUID, actor_id: uuid.UUID, changes: TicketChanges
) -> Ticket:
    async with _transaction(db):
        ticket = await staff_ticket_repository.get_ticket(db, ticket_uuid, for_update=True)
        if ticket is None:
            raise TicketNotFound()
        events: list[tuple[TicketEventType, str | None, str | None]] = []
        target_status = changes.status

        if changes.assign:
            new_assignee = changes.assigned_to
            if new_assignee is not None:
                staff = await staff_repository.get_staff_user_by_id(db, new_assignee)
                if staff is None or not staff.is_active:
                    raise InvalidAssignee()
            if new_assignee != ticket.assigned_to:
                events.append((TicketEventType.ASSIGNED, _value(ticket.assigned_to), _value(new_assignee)))
                ticket.assigned_to = new_assignee
                if target_status is None:
                    if new_assignee is not None and ticket.status == TicketStatus.OPEN:
                        target_status = TicketStatus.ASSIGNED
                    elif new_assignee is None and ticket.status == TicketStatus.ASSIGNED:
                        target_status = TicketStatus.OPEN

        if changes.priority is not None and changes.priority != ticket.priority:
            events.append((TicketEventType.PRIORITY_CHANGED, ticket.priority.value, changes.priority.value))
            ticket.priority = changes.priority

        if target_status is not None and target_status != ticket.status:
            previous = ticket.status
            events.append((TicketEventType.STATUS_CHANGED, previous.value, target_status.value))
            ticket.status = target_status
            if target_status == TicketStatus.RESOLVED:
                ticket.resolved_at = datetime.now(UTC)
            elif target_status not in _CLOSED_STATES:
                ticket.resolved_at = None
            if ticket.conversation_id is not None:
                if target_status in _CLOSED_STATES:
                    await staff_ticket_repository.set_conversation_status(
                        db, ticket.conversation_id, _CONVERSATION_FOR[target_status]
                    )
                elif previous in _CLOSED_STATES:
                    await staff_ticket_repository.set_conversation_status(
                        db, ticket.conversation_id, ConversationStatus.ESCALATED
                    )

        for event_type, old, new in events:
            await staff_ticket_repository.add_event(db, ticket.id, event_type, actor_id, old, new)
    if events:
        logger.info("ticket_updated: %s by=%s changes=%d", ticket.display_number, actor_id, len(events))
    return ticket


async def add_note(db: AsyncSession, ticket_uuid: uuid.UUID, actor_id: uuid.UUID, body: str) -> TicketNote:
    text = body.strip()
    if not text:
        raise EmptyNote()
    async with _transaction(db):
        ticket = await staff_ticket_repository.get_ticket(db, ticket_uuid)
        if ticket is None:
            raise TicketNotFound()
        note = await staff_ticket_repository.add_note(db, ticket.id, actor_id, text[:MAX_NOTE_CHARS])
        await staff_ticket_repository.add_event(db, ticket.id, TicketEventType.NOTE_ADDED, actor_id, None, None)
    return note


async def ticket_for_resend(db: AsyncSession, ticket_uuid: uuid.UUID) -> Ticket:
    ticket = await staff_ticket_repository.get_ticket(db, ticket_uuid)
    if ticket is None:
        raise TicketNotFound()
    if not ticket.customer_email:
        raise NoCustomerEmail()
    return ticket


async def erase_customer_data(db: AsyncSession, ticket_uuid: uuid.UUID, actor_id: uuid.UUID) -> int:
    """Admin only (enforced at the route). Nulls the customer's email, name
    and own words on the ticket and erases the conversation transcript
    (spec 16.1). The ticket row, its staff summary and the audit log stay.
    Returns the number of transcript messages erased."""
    async with _transaction(db):
        ticket = await staff_ticket_repository.get_ticket(db, ticket_uuid, for_update=True)
        if ticket is None:
            raise TicketNotFound()
        ticket.customer_email = None
        ticket.customer_name = None
        ticket.issue_description = None
        erased = (
            await staff_ticket_repository.erase_transcript(db, ticket.conversation_id) if ticket.conversation_id else 0
        )
        await staff_ticket_repository.add_event(
            db, ticket.id, TicketEventType.CUSTOMER_DATA_DELETED, actor_id, None, f"{erased} messages"
        )
    logger.info("ticket_customer_data_erased: %s by=%s messages=%d", ticket.display_number, actor_id, erased)
    return erased
