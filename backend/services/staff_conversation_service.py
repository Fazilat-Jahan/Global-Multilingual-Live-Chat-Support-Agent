"""Staff conversation views (spec 18.1, 18.2): list with message counts and
linked tickets, and detail with the transcript."""

import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from backend.db import staff_conversation_repository, staff_ticket_repository
from backend.db.models import Conversation, Message, Ticket
from backend.db.staff_conversation_repository import ConversationFilters, ConversationRow


class ConversationNotFound(Exception):
    pass


@dataclass(frozen=True)
class ConversationPage:
    rows: list[ConversationRow]
    total: int
    tickets: dict[uuid.UUID, list[Ticket]]


@dataclass(frozen=True)
class ConversationDetail:
    conversation: Conversation
    transcript: list[Message]
    tickets: list[Ticket]


async def list_conversations(
    db: AsyncSession, filters: ConversationFilters, sort: str, page: int, page_size: int
) -> ConversationPage:
    rows, total = await staff_conversation_repository.list_conversations_page(
        db, filters, sort, (page - 1) * page_size, page_size
    )
    tickets = await staff_conversation_repository.tickets_for_conversations(db, [r.conversation.id for r in rows])
    return ConversationPage(rows, total, tickets)


async def get_detail(db: AsyncSession, conversation_id: uuid.UUID) -> ConversationDetail:
    conversation = await staff_conversation_repository.get_conversation(db, conversation_id)
    if conversation is None:
        raise ConversationNotFound()
    transcript = await staff_ticket_repository.list_transcript(db, conversation.id)
    tickets = await staff_conversation_repository.tickets_for_conversations(db, [conversation.id])
    return ConversationDetail(conversation, transcript, tickets.get(conversation.id, []))
