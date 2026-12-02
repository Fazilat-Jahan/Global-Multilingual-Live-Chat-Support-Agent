"""Staff conversation endpoints (spec 18.1, 18.2): list and detail.

List rows carry date, language, message count, status, escalated flag, the
linked ticket numbers and the 👎 count. The 👎 count is `null` until
message feedback exists (chunk 24.6); see D-027. Read-only, so any staff
member may use them. Route -> staff_conversation_service.
"""

import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.errors import ApiError
from backend.api.staff.schemas import TranscriptMessageOut, transcript_message
from backend.auth.staff_auth import StaffDep
from backend.db.connection import get_db
from backend.db.models import Conversation, ConversationStatus, Ticket
from backend.db.staff_conversation_repository import CONVERSATION_SORTS, ConversationFilters
from backend.services import staff_conversation_service
from backend.services.staff_conversation_service import ConversationNotFound

router = APIRouter(prefix="/api/staff/conversations", tags=["staff-conversations"])
DbDep = Annotated[AsyncSession, Depends(get_db)]


class LinkedTicketOut(BaseModel):
    id: str
    number: str
    status: str


class ConversationSummaryOut(BaseModel):
    id: str
    created_at: datetime
    updated_at: datetime
    language: str | None
    status: str
    escalated: bool
    message_count: int
    thumbs_down: int | None
    tickets: list[LinkedTicketOut]


class ConversationPageOut(BaseModel):
    items: list[ConversationSummaryOut]
    page: int
    page_size: int
    total: int


class ConversationDetailOut(ConversationSummaryOut):
    transcript: list[TranscriptMessageOut]


def _tickets(tickets: list[Ticket]) -> list[LinkedTicketOut]:
    return [LinkedTicketOut(id=str(t.id), number=t.display_number, status=t.status.value) for t in tickets]


def _summary(conversation: Conversation, message_count: int, tickets: list[Ticket]) -> dict:
    return {
        "id": str(conversation.id),
        "created_at": conversation.created_at,
        "updated_at": conversation.updated_at,
        "language": conversation.detected_language,
        "status": conversation.status.value,
        "escalated": conversation.escalated_at is not None or conversation.status == ConversationStatus.ESCALATED,
        "message_count": message_count,
        "thumbs_down": None,  # message_feedback arrives in 24.6
        "tickets": _tickets(tickets),
    }


def _day_start(value: date) -> datetime:
    return datetime.combine(value, time.min, tzinfo=UTC)


@router.get("")
async def list_conversations(
    staff: StaffDep,
    db: DbDep,
    status: ConversationStatus | None = None,
    language: Annotated[str | None, Query(max_length=16)] = None,
    escalated: bool | None = None,
    from_: Annotated[date | None, Query(alias="from")] = None,
    to: date | None = None,
    sort: str = "-created_at",
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 25,
) -> ConversationPageOut:
    if sort not in CONVERSATION_SORTS:
        raise ApiError(422, "INVALID_SORT", f"sort must be one of: {', '.join(sorted(CONVERSATION_SORTS))}.")
    filters = ConversationFilters(
        status=status,
        language=language or None,
        escalated=escalated,
        created_from=_day_start(from_) if from_ else None,
        created_to=_day_start(to + timedelta(days=1)) if to else None,
    )
    result = await staff_conversation_service.list_conversations(db, filters, sort, page, page_size)
    return ConversationPageOut(
        items=[
            ConversationSummaryOut(
                **_summary(r.conversation, r.message_count, result.tickets.get(r.conversation.id, []))
            )
            for r in result.rows
        ],
        page=page,
        page_size=page_size,
        total=result.total,
    )


@router.get("/{conversation_id}")
async def get_conversation(conversation_id: uuid.UUID, staff: StaffDep, db: DbDep) -> ConversationDetailOut:
    try:
        detail = await staff_conversation_service.get_detail(db, conversation_id)
    except ConversationNotFound:
        raise ApiError(404, "CONVERSATION_NOT_FOUND", "Conversation not found.") from None
    return ConversationDetailOut(
        **_summary(detail.conversation, len(detail.transcript), detail.tickets),
        transcript=[transcript_message(m) for m in detail.transcript],
    )
