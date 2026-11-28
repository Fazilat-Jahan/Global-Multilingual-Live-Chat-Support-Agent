"""Chunk 20.2: ticket_service against real Postgres + Redis — create,
duplicate detection, each abuse limit, conversation marked ESCALATED."""

import uuid

import pytest

from backend.db import repository
from backend.db.connection import AsyncSessionLocal, engine
from backend.db.models import ConversationStatus, TicketPriority, TicketStatus
from backend.services import ticket_service
from backend.services.ticket_service import TicketOutcome, TicketRequest


@pytest.fixture(autouse=True)
async def _dispose_engine_after():
    yield
    await engine.dispose()


async def _conversation() -> tuple[str, uuid.UUID]:
    session_id = f"s-{uuid.uuid4()}"
    async with AsyncSessionLocal() as db:
        conversation = await repository.get_or_create_conversation(db, session_id)
    return session_id, conversation.id


def _request(session_id: str, conversation_id: uuid.UUID | None, **overrides) -> TicketRequest:
    values = {
        "session_id": session_id,
        "conversation_id": conversation_id,
        "customer_email": f"{uuid.uuid4().hex[:10]}@example.com",
        "issue_description": "Mera parcel toota hua aaya",
        "summary_for_staff": "Customer received a damaged parcel.",
        "customer_language": "ur-Latn",
        "priority": TicketPriority.HIGH,
        "customer_name": "Ayesha",
        "client_ip": f"10.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}",
    }
    values.update(overrides)
    return TicketRequest(**values)


@pytest.mark.asyncio
async def test_create_ticket_persists_fields_and_escalates_conversation():
    session_id, conversation_id = await _conversation()
    result = await ticket_service.create_ticket(_request(session_id, conversation_id))

    assert result.outcome == TicketOutcome.CREATED
    assert result.ticket is not None and result.display_number is not None
    assert result.display_number.startswith("T-") and len(result.display_number) >= 8

    async with AsyncSessionLocal() as db:
        ticket = await repository.get_open_ticket_for_conversation(db, conversation_id)
        conversation = await repository.get_conversation_by_id(db, conversation_id)
    assert ticket is not None
    assert ticket.status == TicketStatus.OPEN
    assert (ticket.customer_language, ticket.priority, ticket.customer_name) == (
        "ur-Latn",
        TicketPriority.HIGH,
        "Ayesha",
    )
    assert ticket.issue_description == "Mera parcel toota hua aaya"
    assert conversation is not None
    assert conversation.status == ConversationStatus.ESCALATED and conversation.escalated_at is not None


@pytest.mark.asyncio
async def test_duplicate_escalation_returns_existing_ticket():
    session_id, conversation_id = await _conversation()
    first = await ticket_service.create_ticket(_request(session_id, conversation_id))
    second = await ticket_service.create_ticket(_request(session_id, conversation_id))

    assert second.outcome == TicketOutcome.ALREADY_EXISTS
    assert second.display_number == first.display_number


@pytest.mark.asyncio
async def test_session_limit_two_per_24h():
    session_id = f"s-{uuid.uuid4()}"
    # Separate conversations, so the duplicate rule doesn't apply first.
    results = [await ticket_service.create_ticket(_request(session_id, (await _conversation())[1])) for _ in range(3)]
    assert [r.outcome for r in results] == [TicketOutcome.CREATED, TicketOutcome.CREATED, TicketOutcome.RATE_LIMITED]
    assert results[2].limit == "session"


@pytest.mark.asyncio
async def test_ip_limit_five_per_hour():
    ip = f"192.0.2.{uuid.uuid4().int % 250}"
    outcomes = []
    for _ in range(6):
        session_id, conversation_id = await _conversation()
        outcomes.append(await ticket_service.create_ticket(_request(session_id, conversation_id, client_ip=ip)))
    assert [r.outcome for r in outcomes[:5]] == [TicketOutcome.CREATED] * 5
    assert outcomes[5].outcome == TicketOutcome.RATE_LIMITED and outcomes[5].limit == "ip"


@pytest.mark.asyncio
async def test_email_limit_three_per_24h_case_insensitive():
    email = f"{uuid.uuid4().hex[:10]}@example.com"
    outcomes = []
    for i in range(4):
        session_id, conversation_id = await _conversation()
        typed = email.upper() if i % 2 else email
        outcomes.append(await ticket_service.create_ticket(_request(session_id, conversation_id, customer_email=typed)))
    assert [r.outcome for r in outcomes] == [TicketOutcome.CREATED] * 3 + [TicketOutcome.RATE_LIMITED]
    assert outcomes[3].limit == "email"


@pytest.mark.asyncio
async def test_rate_limited_result_carries_the_existing_ticket_number():
    session_id, conversation_id = await _conversation()
    created = await ticket_service.create_ticket(_request(session_id, conversation_id))
    async with AsyncSessionLocal() as db:
        ticket = await repository.get_open_ticket_for_conversation(db, conversation_id)
        assert ticket is not None
        ticket.status = TicketStatus.RESOLVED
        await db.commit()
    # Same session, second ticket is still within the session limit (2/24 h)...
    again = await ticket_service.create_ticket(_request(session_id, conversation_id))
    assert again.outcome == TicketOutcome.CREATED
    # ...the third is limited and points at the latest ticket.
    async with AsyncSessionLocal() as db:
        latest = await repository.get_open_ticket_for_conversation(db, conversation_id)
        assert latest is not None
        latest.status = TicketStatus.RESOLVED
        await db.commit()
    limited = await ticket_service.create_ticket(_request(session_id, conversation_id))
    assert limited.outcome == TicketOutcome.RATE_LIMITED
    assert limited.display_number == again.display_number != created.display_number


@pytest.mark.asyncio
async def test_customer_email_is_not_in_redis_keys():
    assert "@" not in ticket_service._email_key("Someone@Example.com")
    assert ticket_service._email_key("Someone@Example.com") == ticket_service._email_key("someone@example.com")


@pytest.mark.asyncio
async def test_conversation_stays_escalated_when_customer_keeps_chatting():
    session_id, conversation_id = await _conversation()
    await ticket_service.create_ticket(_request(session_id, conversation_id))
    async with AsyncSessionLocal() as db:
        await repository.update_conversation(
            db, conversation_id, status=ConversationStatus.WAITING_FOR_USER, detected_language="en"
        )
        conversation = await repository.get_conversation_by_id(db, conversation_id)
    assert conversation is not None
    assert conversation.status == ConversationStatus.ESCALATED
    assert conversation.detected_language == "en"


@pytest.mark.asyncio
async def test_team_notification_status_is_stored_per_channel():
    from backend.db.models import DeliveryStatus

    session_id, conversation_id = await _conversation()
    created = await ticket_service.create_ticket(_request(session_id, conversation_id))
    assert created.ticket is not None
    async with AsyncSessionLocal() as db:
        await repository.update_team_notification(
            db,
            created.ticket.id,
            email_status=DeliveryStatus.SENT,
            slack_status=DeliveryStatus.FAILED,
            overall=DeliveryStatus.FAILED,
            increment_retry=True,
        )
        failed = await repository.list_tickets_needing_notification_retry(db, max_retries=3)
    stored = next(t for t in failed if t.id == created.ticket.id)
    assert (stored.team_email_status, stored.team_slack_status) == (DeliveryStatus.SENT, DeliveryStatus.FAILED)
    assert stored.team_notification_status == DeliveryStatus.FAILED and stored.notification_retry_count == 1
