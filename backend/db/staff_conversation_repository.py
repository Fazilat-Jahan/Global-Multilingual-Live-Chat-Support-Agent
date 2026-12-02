"""Staff dashboard conversation queries (spec 18.1, 18.2). Every statement
filters by tenant_id (CLAUDE.md §5 rule 10); never db.get()."""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import get_settings
from backend.db.models import Conversation, ConversationStatus, Message, Ticket

_settings = get_settings()

CONVERSATION_SORTS = {
    "created_at": Conversation.created_at.asc(),
    "-created_at": Conversation.created_at.desc(),
    "updated_at": Conversation.updated_at.asc(),
    "-updated_at": Conversation.updated_at.desc(),
}


@dataclass(frozen=True)
class ConversationFilters:
    status: ConversationStatus | None = None
    language: str | None = None
    escalated: bool | None = None
    created_from: datetime | None = None
    created_to: datetime | None = None


@dataclass(frozen=True)
class ConversationRow:
    conversation: Conversation
    message_count: int


def _filtered(statement: Select, filters: ConversationFilters) -> Select:
    statement = statement.where(Conversation.tenant_id == _settings.tenant_id)
    if filters.status is not None:
        statement = statement.where(Conversation.status == filters.status)
    if filters.language:
        statement = statement.where(Conversation.detected_language == filters.language)
    escalated = or_(Conversation.escalated_at.is_not(None), Conversation.status == ConversationStatus.ESCALATED)
    if filters.escalated is True:
        statement = statement.where(escalated)
    elif filters.escalated is False:
        statement = statement.where(~escalated)
    if filters.created_from is not None:
        statement = statement.where(Conversation.created_at >= filters.created_from)
    if filters.created_to is not None:
        statement = statement.where(Conversation.created_at < filters.created_to)
    return statement


async def list_conversations_page(
    db: AsyncSession, filters: ConversationFilters, sort: str, offset: int, limit: int
) -> tuple[list[ConversationRow], int]:
    total = (await db.execute(_filtered(select(func.count(Conversation.id)), filters))).scalar_one()
    counts = (
        select(Message.conversation_id, func.count(Message.id).label("message_count"))
        .where(Message.tenant_id == _settings.tenant_id)
        .group_by(Message.conversation_id)
        .subquery()
    )
    statement = _filtered(
        select(Conversation, func.coalesce(counts.c.message_count, 0)).outerjoin(
            counts, counts.c.conversation_id == Conversation.id
        ),
        filters,
    )
    rows = await db.execute(
        statement.order_by(CONVERSATION_SORTS[sort], Conversation.id.desc()).offset(offset).limit(limit)
    )
    return [ConversationRow(conversation, int(count)) for conversation, count in rows.all()], int(total or 0)


async def tickets_for_conversations(
    db: AsyncSession, conversation_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[Ticket]]:
    if not conversation_ids:
        return {}
    result = await db.execute(
        select(Ticket)
        .where(Ticket.conversation_id.in_(conversation_ids), Ticket.tenant_id == _settings.tenant_id)
        .order_by(Ticket.created_at)
    )
    grouped: dict[uuid.UUID, list[Ticket]] = {}
    for ticket in result.scalars().all():
        if ticket.conversation_id is not None:
            grouped.setdefault(ticket.conversation_id, []).append(ticket)
    return grouped


async def get_conversation(db: AsyncSession, conversation_id: uuid.UUID) -> Conversation | None:
    result = await db.execute(
        select(Conversation).where(Conversation.id == conversation_id, Conversation.tenant_id == _settings.tenant_id)
    )
    return result.scalar_one_or_none()
