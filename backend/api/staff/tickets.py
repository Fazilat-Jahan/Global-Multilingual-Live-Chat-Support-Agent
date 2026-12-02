"""Staff ticket endpoints (spec 18.2). Route -> staff_ticket_service.

All routes require a staff session (agents and admins); deleting customer
data requires an admin. Mutations need `X-Requested-With: dashboard`
(enforced by require_staff). Pagination: page (1-based), page_size default
25, max 100 -> {items, page, page_size, total}.
"""

import logging
import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.errors import ApiError
from backend.auth.staff_auth import AdminDep, StaffDep
from backend.db.connection import get_db
from backend.db.models import Message, Ticket, TicketPriority, TicketStatus
from backend.db.staff_ticket_repository import SORTS, TicketFilters
from backend.notifications.customer import send_customer_confirmation
from backend.services import staff_ticket_service
from backend.services.staff_ticket_service import (
    EmptyNote,
    InvalidAssignee,
    NoCustomerEmail,
    TicketChanges,
    TicketNotFound,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/staff/tickets", tags=["staff-tickets"])
DbDep = Annotated[AsyncSession, Depends(get_db)]

DEFAULT_PAGE_SIZE = 25
MAX_PAGE_SIZE = 100


# --- response models -------------------------------------------------------------


class TicketSummaryOut(BaseModel):
    id: str
    number: str
    status: str
    priority: str
    customer_email: str | None
    customer_name: str | None
    customer_language: str
    summary: str
    assigned_to: str | None
    assignee_name: str | None
    customer_email_status: str
    team_notification_status: str
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None


class TicketPageOut(BaseModel):
    items: list[TicketSummaryOut]
    page: int
    page_size: int
    total: int


class TranscriptMessageOut(BaseModel):
    id: str
    role: str
    content: str | None
    agent: str | None
    created_at: datetime
    is_deleted: bool


class NoteOut(BaseModel):
    id: str
    author_id: str | None
    author_name: str | None
    body: str
    created_at: datetime


class EventOut(BaseModel):
    id: str
    event_type: str
    actor_id: str | None
    actor_name: str | None
    old_value: str | None
    new_value: str | None
    created_at: datetime


class TicketDetailOut(TicketSummaryOut):
    conversation_id: str | None
    issue_description: str | None
    reason: str
    team_email_status: str | None
    team_slack_status: str | None
    transcript: list[TranscriptMessageOut]
    notes: list[NoteOut]
    events: list[EventOut]


def _summary(ticket: Ticket, assignee_name: str | None) -> dict:
    return {
        "id": str(ticket.id),
        "number": ticket.display_number,
        "status": ticket.status.value,
        "priority": ticket.priority.value,
        "customer_email": ticket.customer_email,
        "customer_name": ticket.customer_name,
        "customer_language": ticket.customer_language,
        "summary": ticket.summary,
        "assigned_to": str(ticket.assigned_to) if ticket.assigned_to else None,
        "assignee_name": assignee_name,
        "customer_email_status": ticket.customer_email_status.value,
        "team_notification_status": ticket.team_notification_status.value,
        "created_at": ticket.created_at,
        "updated_at": ticket.updated_at,
        "resolved_at": ticket.resolved_at,
    }


def _message(message: Message) -> TranscriptMessageOut:
    return TranscriptMessageOut(
        id=str(message.id),
        role=message.role,
        content=message.content,
        agent=message.agent,
        created_at=message.created_at,
        is_deleted=message.is_deleted,
    )


# --- request models ------------------------------------------------------------------


class TicketPatchIn(BaseModel):
    status: TicketStatus | None = None
    priority: TicketPriority | None = None
    # Present = change the assignee; null = unassign.
    assigned_to: uuid.UUID | None = None

    model_config = {"extra": "forbid"}


class NoteIn(BaseModel):
    body: str = Field(min_length=1, max_length=staff_ticket_service.MAX_NOTE_CHARS)


def _not_found() -> ApiError:
    return ApiError(404, "TICKET_NOT_FOUND", "Ticket not found.")


def _range_start(value: date | None) -> datetime | None:
    return datetime.combine(value, time.min, tzinfo=UTC) if value else None


# --- routes --------------------------------------------------------------------------


@router.get("")
async def list_tickets(
    staff: StaffDep,
    db: DbDep,
    status: TicketStatus | None = None,
    priority: TicketPriority | None = None,
    language: Annotated[str | None, Query(max_length=16)] = None,
    assignee: Annotated[str | None, Query(description="staff id, 'me' or 'unassigned'")] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    from_: Annotated[date | None, Query(alias="from")] = None,
    to: date | None = None,
    sort: Annotated[str, Query()] = "-created_at",
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
) -> TicketPageOut:
    if sort not in SORTS:
        raise ApiError(422, "INVALID_SORT", f"sort must be one of: {', '.join(sorted(SORTS))}.")
    assignee_id: uuid.UUID | None = None
    unassigned = False
    if assignee == "me":
        assignee_id = staff.id
    elif assignee == "unassigned":
        unassigned = True
    elif assignee:
        try:
            assignee_id = uuid.UUID(assignee)
        except ValueError:
            raise ApiError(422, "INVALID_ASSIGNEE", "assignee must be a staff id, 'me' or 'unassigned'.") from None
    filters = TicketFilters(
        status=status,
        priority=priority,
        language=language or None,
        assignee=assignee_id,
        unassigned=unassigned,
        q=(q or "").strip() or None,
        created_from=_range_start(from_),
        created_to=_range_start(to + timedelta(days=1)) if to else None,  # `to` is inclusive
    )
    result = await staff_ticket_service.list_tickets(db, filters, sort, page, page_size)
    return TicketPageOut(
        items=[
            TicketSummaryOut(**_summary(t, result.assignee_names.get(t.assigned_to) if t.assigned_to else None))
            for t in result.items
        ],
        page=page,
        page_size=page_size,
        total=result.total,
    )


@router.get("/{ticket_id}")
async def get_ticket(ticket_id: uuid.UUID, staff: StaffDep, db: DbDep) -> TicketDetailOut:
    try:
        detail = await staff_ticket_service.get_detail(db, ticket_id)
    except TicketNotFound:
        raise _not_found() from None
    ticket = detail.ticket
    return TicketDetailOut(
        **_summary(ticket, detail.assignee_name),
        conversation_id=str(ticket.conversation_id) if ticket.conversation_id else None,
        issue_description=ticket.issue_description,
        reason=ticket.reason,
        team_email_status=ticket.team_email_status.value if ticket.team_email_status else None,
        team_slack_status=ticket.team_slack_status.value if ticket.team_slack_status else None,
        transcript=[_message(m) for m in detail.transcript],
        notes=[
            NoteOut(
                id=str(note.id),
                author_id=str(note.author_id) if note.author_id else None,
                author_name=name,
                body=note.body,
                created_at=note.created_at,
            )
            for note, name in detail.notes
        ],
        events=[
            EventOut(
                id=str(event.id),
                event_type=event.event_type.value,
                actor_id=str(event.actor_id) if event.actor_id else None,
                actor_name=name,
                old_value=event.old_value,
                new_value=event.new_value,
                created_at=event.created_at,
            )
            for event, name in detail.events
        ],
    )


@router.patch("/{ticket_id}")
async def update_ticket(ticket_id: uuid.UUID, body: TicketPatchIn, staff: StaffDep, db: DbDep) -> dict[str, str]:
    changes = TicketChanges(
        status=body.status,
        priority=body.priority,
        assign="assigned_to" in body.model_fields_set,
        assigned_to=body.assigned_to,
    )
    try:
        ticket = await staff_ticket_service.update_ticket(db, ticket_id, staff.id, changes)
    except TicketNotFound:
        raise _not_found() from None
    except InvalidAssignee:
        raise ApiError(422, "INVALID_ASSIGNEE", "Assign the ticket to an active staff member.") from None
    return {"id": str(ticket.id), "status": ticket.status.value, "priority": ticket.priority.value}


@router.post("/{ticket_id}/notes", status_code=201)
async def add_note(ticket_id: uuid.UUID, body: NoteIn, staff: StaffDep, db: DbDep) -> NoteOut:
    try:
        note = await staff_ticket_service.add_note(db, ticket_id, staff.id, body.body)
    except TicketNotFound:
        raise _not_found() from None
    except EmptyNote:
        raise ApiError(422, "EMPTY_NOTE", "Write something in the note.") from None
    return NoteOut(
        id=str(note.id), author_id=str(staff.id), author_name=staff.name, body=note.body, created_at=note.created_at
    )


@router.post("/{ticket_id}/resend-confirmation", status_code=202)
async def resend_confirmation(
    ticket_id: uuid.UUID, staff: StaffDep, db: DbDep, background: BackgroundTasks
) -> dict[str, str]:
    try:
        ticket = await staff_ticket_service.ticket_for_resend(db, ticket_id)
    except TicketNotFound:
        raise _not_found() from None
    except NoCustomerEmail:
        raise ApiError(409, "NO_CUSTOMER_EMAIL", "This ticket has no customer email to send to.") from None
    background.add_task(send_customer_confirmation, ticket, actor_id=staff.id)
    logger.info("ticket_confirmation_resend_queued: %s by=%s", ticket.display_number, staff.id)
    return {"status": "queued"}


@router.delete("/{ticket_id}/customer-data")
async def delete_customer_data(ticket_id: uuid.UUID, admin: AdminDep, db: DbDep) -> dict[str, int | str]:
    try:
        erased = await staff_ticket_service.erase_customer_data(db, ticket_id, admin.id)
    except TicketNotFound:
        raise _not_found() from None
    return {"status": "deleted", "messages_erased": erased}
