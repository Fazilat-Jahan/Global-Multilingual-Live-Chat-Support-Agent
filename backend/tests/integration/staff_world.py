"""Shared staff-dashboard integration helpers (21.3+): a TestClient over the
real app with its own NullPool session per request (no pooled connection
crosses event loops, G4), and helpers that create staff users, tickets and
read rows back. Loaded as a pytest plugin from conftest.py."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from backend.auth.staff_auth import STAFF_COOKIE_NAME, create_session_token, hash_password
from backend.config import get_settings
from backend.db import repository, staff_repository
from backend.db.connection import get_db
from backend.db.models import Conversation, ConversationStatus, StaffRole, Ticket, TicketPriority
from backend.main import app

CSRF = {"X-Requested-With": "dashboard"}
LANG = "zz"  # unique language code isolates ticket tests in list queries


def engine_for_test():
    return create_async_engine(get_settings().database_url, poolclass=NullPool)


class World:
    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.tag = uuid.uuid4().hex[:8]

    def run(self, fn) -> Any:
        assert self.client.portal is not None
        return self.client.portal.call(fn)

    def staff(self, role: StaffRole = StaffRole.AGENT, *, active: bool = True) -> tuple[uuid.UUID, str]:
        async def create() -> tuple[uuid.UUID, str]:
            engine = engine_for_test()
            async with async_sessionmaker(engine, class_=AsyncSession)() as db:
                user = await staff_repository.create_staff_user(
                    db,
                    f"s-{uuid.uuid4().hex[:10]}@example.com",
                    f"Staff {self.tag}",
                    hash_password("password-123"),
                    role,
                )
                result = (user.id, user.password_hash)
                if not active:
                    user.is_active = False
                    await db.commit()
            await engine.dispose()
            return result

        return self.run(create)

    def login_as(self, staff: tuple[uuid.UUID, str]) -> None:
        token, _ = create_session_token(*staff)
        self.client.cookies.set(STAFF_COOKIE_NAME, token)

    def ticket(self, *, priority: TicketPriority = TicketPriority.NORMAL, name: str = "Ayesha", minutes_ago: int = 0):
        async def create() -> tuple[uuid.UUID, uuid.UUID]:
            engine = engine_for_test()
            async with async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)() as db:
                conversation = await repository.get_or_create_conversation(db, f"s-{uuid.uuid4()}")
                await repository.add_message(db, conversation.id, "user", "Mera parcel toota hua aaya")
                await repository.add_message(
                    db, conversation.id, "assistant", "Ticket ban gaya.", agent="Escalation Agent"
                )
                ticket = await repository.insert_ticket(
                    db,
                    ticket_id=f"TCK-{uuid.uuid4().hex[:8]}",
                    conversation_id=conversation.id,
                    customer_email=f"{self.tag}-{uuid.uuid4().hex[:6]}@example.com",
                    customer_name=name,
                    customer_language=LANG,
                    issue_description=f"parcel damaged {self.tag}",
                    summary=f"Damaged parcel {self.tag}",
                    reason="damaged_item",
                    priority=priority,
                )
                ticket.created_at = datetime.now(UTC) - timedelta(minutes=minutes_ago)
                await repository.set_conversation_escalated(db, conversation.id)
                await db.commit()
                result = (ticket.id, conversation.id)
            await engine.dispose()
            return result

        return self.run(create)

    def conversation_status(self, conversation_id: uuid.UUID) -> ConversationStatus:
        async def read() -> ConversationStatus:
            engine = engine_for_test()
            async with async_sessionmaker(engine, class_=AsyncSession)() as db:
                status = (
                    await db.execute(select(Conversation.status).where(Conversation.id == conversation_id))
                ).scalar_one()
            await engine.dispose()
            return status

        return self.run(read)

    def ticket_row(self, ticket_id: uuid.UUID) -> Ticket:
        async def read() -> Ticket:
            engine = engine_for_test()
            async with async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)() as db:
                row = (await db.execute(select(Ticket).where(Ticket.id == ticket_id))).scalar_one()
            await engine.dispose()
            return row

        return self.run(read)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    monkeypatch.setattr(get_settings(), "staff_jwt_secret", "t" * 40)
    engine = engine_for_test()
    sessions = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def db():
        async with sessions() as session:
            yield session

    app.dependency_overrides[get_db] = db
    try:
        with TestClient(app) as client:
            yield World(client)
    finally:
        app.dependency_overrides.pop(get_db, None)
