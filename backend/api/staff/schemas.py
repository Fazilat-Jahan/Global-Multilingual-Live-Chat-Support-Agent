"""Response pieces shared by staff endpoints."""

from datetime import datetime

from pydantic import BaseModel

from backend.db.models import Message


class TranscriptMessageOut(BaseModel):
    id: str
    role: str
    content: str | None
    agent: str | None
    created_at: datetime
    is_deleted: bool


def transcript_message(message: Message) -> TranscriptMessageOut:
    return TranscriptMessageOut(
        id=str(message.id),
        role=message.role,
        content=message.content,
        agent=message.agent,
        created_at=message.created_at,
        is_deleted=message.is_deleted,
    )
