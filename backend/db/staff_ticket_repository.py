"""Staff dashboard ticket queries (spec 18.2). Every statement filters by
tenant_id (CLAUDE.md §5 rule 10); never db.get(). Functions that write do
not commit: the service owns the transaction so the change and its
ticket_events audit row commit together."""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Select, String, cast, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import get_settings
from backend.db.models import (
    Conversation,
    ConversationStatus,
    Message,
    StaffUser,
    Ticket,
    TicketEvent,
    TicketEventType,
    TicketNote,
    TicketPriority,
    TicketStatus,
)

_settings = get_settings()

# Sort keys the dashboard may request (spec 18.2 "sort"); "-" = descending.
SORTS = {
    "created_at": Ticket.created_at.asc(),
    "-created_at": Ticket.created_at.desc(),
    "updated_at": Ticket.updated_at.asc(),
    "-updated_at": Ticket.updated_at.desc(),
    "number": Ticket.number.asc(),
    "-number": Ticket.number.desc(),
    "priority": Ticket.priority.asc(),
    "-priority": Ticket.priority.desc(),
}


@dataclass(frozen=True)
class TicketFilters:
    status: TicketStatus | None = None
    priority: TicketPriority | None = None
    language: str | None = None
    # A staff user id, or None for "any"; unassigned=True means assigned_to IS NULL.
    assignee: uuid.UUID | None = None
    unassigned: bool = False
    q: str | None = None
    created_from: datetime | None = None
    created_to: datetime | None = None


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _ticket_number(q: str) -> int | None:
    """`T-000142`, `t-142` or `142` → 142."""
    digits = q.strip().upper().removeprefix("T-").removeprefix("T")
    return int(digits) if digits.isdigit() and len(digits) <= 9 else None


def _filtered(statement: Select, filters: TicketFilters) -> Select:
    statement = statement.where(Ticket.tenant_id == _settings.tenant_id)
    if filters.status is not None:
        statement = statement.where(Ticket.status == filters.status)
    if filters.priority is not None:
        statement = statement.where(Ticket.priority == filters.priority)
    if filters.language:
        statement = statement.where(Ticket.customer_language == filters.language)
    if filters.unassigned:
        statement = statement.where(Ticket.assigned_to.is_(None))
    elif filters.assignee is not None:
        statement = statement.where(Ticket.assigned_to == filters.assignee)
    if filters.created_from is not None:
        statement = statement.where(Ticket.created_at >= filters.created_from)
    if filters.created_to is not None:
        statement = statement.where(Ticket.created_at < filters.created_to)
    if filters.q:
        pattern = f"%{_escape_like(filters.q.strip())}%"
        conditions = [
            Ticket.customer_email.ilike(pattern, escape="\\"),
            Ticket.customer_name.ilike(pattern, escape="\\"),
            Ticket.summary.ilike(pattern, escape="\\"),
            Ticket.issue_description.ilike(pattern, escape="\\"),
            cast(Ticket.number, String).like(pattern, escape="\\"),
        ]
        number = _ticket_number(filters.q)
        if number is not None:
            conditions.append(Ticket.number == number)
        statement = statement.where(or_(*conditions))
    return statement


async def list_tickets_page(
    db: AsyncSession, filters: TicketFilters, sort: str, offset: int, limit: int
) -> tuple[list[Ticket], int]:
    total = (await db.execute(_filtered(select(func.count(Ticket.id)), filters))).scalar_one()
    order = [SORTS[sort], Ticket.number.desc()]
    rows = await db.execute(_filtered(select(Ticket), filters).order_by(*order).offset(offset).limit(limit))
    return list(rows.scalars().all()), int(total or 0)


async def get_ticket(db: AsyncSession, ticket_uuid: uuid.UUID, *, for_update: bool = False) -> Ticket | None:
    statement = select(Ticket).where(Ticket.id == ticket_uuid, Ticket.tenant_id == _settings.tenant_id)
    if for_update:
        statement = statement.with_for_update()
    return (await db.execute(statement)).scalar_one_or_none()


async def list_transcript(db: AsyncSession, conversation_id: uuid.UUID) -> list[Message]:
    result = await db.execute(
        select(Message)
        .where(Message.conversation_id == conversation_id, Message.tenant_id == _settings.tenant_id)
        .order_by(Message.created_at, Message.id)
    )
    return list(result.scalars().all())


async def list_notes(db: AsyncSession, ticket_uuid: uuid.UUID) -> list[tuple[TicketNote, str | None]]:
    result = await db.execute(
        select(TicketNote, StaffUser.name)
        .outerjoin(StaffUser, (StaffUser.id == TicketNote.author_id) & (StaffUser.tenant_id == _settings.tenant_id))
        .where(TicketNote.ticket_id == ticket_uuid, TicketNote.tenant_id == _settings.tenant_id)
        .order_by(TicketNote.created_at, TicketNote.id)
    )
    return [(note, name) for note, name in result.all()]


async def list_events(db: AsyncSession, ticket_uuid: uuid.UUID) -> list[tuple[TicketEvent, str | None]]:
    result = await db.execute(
        select(TicketEvent, StaffUser.name)
        .outerjoin(StaffUser, (StaffUser.id == TicketEvent.actor_id) & (StaffUser.tenant_id == _settings.tenant_id))
        .where(TicketEvent.ticket_id == ticket_uuid, TicketEvent.tenant_id == _settings.tenant_id)
        .order_by(TicketEvent.created_at, TicketEvent.id)
    )
    return [(event, name) for event, name in result.all()]


async def staff_names(db: AsyncSession, staff_ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not staff_ids:
        return {}
    result = await db.execute(
        select(StaffUser.id, StaffUser.name, StaffUser.email).where(
            StaffUser.id.in_(staff_ids), StaffUser.tenant_id == _settings.tenant_id
        )
    )
    return {row.id: row.name or row.email for row in result.all()}


async def add_event(
    db: AsyncSession,
    ticket_uuid: uuid.UUID,
    event_type: TicketEventType,
    actor_id: uuid.UUID | None,
    old_value: str | None = None,
    new_value: str | None = None,
) -> None:
    db.add(
        TicketEvent(
            tenant_id=_settings.tenant_id,
            ticket_id=ticket_uuid,
            actor_id=actor_id,
            event_type=event_type,
            old_value=old_value,
            new_value=new_value,
        )
    )


async def add_note(db: AsyncSession, ticket_uuid: uuid.UUID, author_id: uuid.UUID, body: str) -> TicketNote:
    note = TicketNote(tenant_id=_settings.tenant_id, ticket_id=ticket_uuid, author_id=author_id, body=body)
    db.add(note)
    await db.flush()
    return note


async def set_conversation_status(db: AsyncSession, conversation_id: uuid.UUID, status: ConversationStatus) -> None:
    await db.execute(
        update(Conversation)
        .where(Conversation.id == conversation_id, Conversation.tenant_id == _settings.tenant_id)
        .values(status=status)
    )


async def erase_transcript(db: AsyncSession, conversation_id: uuid.UUID) -> int:
    """Same shape as retention: content nulled, row kept for analytics."""
    result = await db.execute(
        update(Message)
        .where(
            Message.conversation_id == conversation_id,
            Message.tenant_id == _settings.tenant_id,
            Message.is_deleted.is_(False),
        )
        .values(is_deleted=True, content=None)
    )
    return int(result.rowcount or 0)
