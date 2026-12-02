"""Chunk 21.1 against real Postgres: create_admin stores an argon2id admin,
emails are unique per tenant (case-insensitive), the stored hash verifies,
and tickets.assigned_to is a real FK to staff_users (ON DELETE SET NULL);
notes/events reference tickets and staff."""

import uuid

import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from backend.auth.staff_auth import hash_password, verify_password
from backend.db import repository, staff_repository
from backend.db.connection import AsyncSessionLocal, engine
from backend.db.models import StaffRole, StaffUser, Ticket, TicketEvent, TicketEventType, TicketNote
from backend.scripts import create_admin as cli


@pytest.fixture(autouse=True)
async def _dispose_engine_after():
    yield
    await engine.dispose()


def _email() -> str:
    return f"staff-{uuid.uuid4().hex[:10]}@example.com"


@pytest.mark.asyncio
async def test_create_admin_persists_an_active_admin_with_a_verifiable_hash():
    email = _email()
    assert await cli.create_admin(email.upper(), "Owner", hash_password("s3cure-pass!")) is True
    async with AsyncSessionLocal() as db:
        user = await staff_repository.get_staff_user_by_email(db, email)
    assert user is not None
    assert user.email == email  # stored lowercased
    assert user.role == StaffRole.ADMIN and user.is_active
    assert verify_password(user.password_hash, "s3cure-pass!")
    assert not verify_password(user.password_hash, "wrong-password")


@pytest.mark.asyncio
async def test_create_admin_refuses_an_existing_email_case_insensitively():
    email = _email()
    assert await cli.create_admin(email, "", hash_password("s3cure-pass!")) is True
    assert await cli.create_admin(email.upper(), "", hash_password("other-pass-123")) is False


@pytest.mark.asyncio
async def test_staff_email_is_unique_per_tenant_in_the_database():
    email = _email()
    async with AsyncSessionLocal() as db:
        await staff_repository.create_staff_user(db, email, "A", "h", StaffRole.AGENT)
        with pytest.raises(IntegrityError):
            await staff_repository.create_staff_user(db, email, "B", "h", StaffRole.AGENT)


@pytest.mark.asyncio
async def test_assigned_to_is_a_foreign_key_that_nulls_when_staff_is_deleted():
    async with AsyncSessionLocal() as db:
        staff = await staff_repository.create_staff_user(db, _email(), "Agent", "h", StaffRole.AGENT)
        conversation = await repository.get_or_create_conversation(db, f"s-{uuid.uuid4()}")
        ticket = await repository.create_ticket(
            db,
            ticket_id=f"TCK-{uuid.uuid4().hex[:8]}",
            conversation_id=conversation.id,
            reason="test",
            summary="s",
            priority="normal",
            customer_email="c@example.com",
            customer_name=None,
            customer_language="en",
            issue_description="issue",
        )
        ticket_id, staff_id = ticket.id, staff.id
        ticket.assigned_to = staff_id
        db.add(TicketNote(ticket_id=ticket.id, author_id=staff.id, body="internal"))
        db.add(TicketEvent(ticket_id=ticket.id, actor_id=staff.id, event_type=TicketEventType.ASSIGNED))
        await db.commit()

        # An assignee that is not a staff user is refused.
        ticket.assigned_to = uuid.uuid4()
        with pytest.raises(IntegrityError):
            await db.commit()
        await db.rollback()

        await db.execute(delete(StaffUser).where(StaffUser.id == staff_id))
        await db.commit()
        db.expire_all()
        refreshed = (await db.execute(select(Ticket).where(Ticket.id == ticket_id))).scalar_one()
        event = (await db.execute(select(TicketEvent).where(TicketEvent.ticket_id == ticket_id))).scalar_one()
        note = (await db.execute(select(TicketNote).where(TicketNote.ticket_id == ticket_id))).scalar_one()
    assert refreshed.assigned_to is None
    assert event.actor_id is None and event.event_type == TicketEventType.ASSIGNED
    assert note.author_id is None and note.body == "internal"
