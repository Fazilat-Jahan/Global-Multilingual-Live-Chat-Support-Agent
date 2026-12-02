import uuid
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import get_settings
from backend.db.models import (
    Conversation,
    ConversationStatus,
    DeliveryStatus,
    LlmUsageDaily,
    Message,
    Ticket,
    TicketPriority,
    TicketStatus,
)
from backend.observability import metrics

_settings = get_settings()

# Spec 11.1 session expiry thresholds. Anonymous sessions (no customer_id)
# use the shorter inactivity window; authenticated sessions get the longer
# one. Both are capped by the same 30-day absolute max lifetime regardless
# of activity.
_ANONYMOUS_INACTIVITY = timedelta(hours=24)
_AUTHENTICATED_INACTIVITY = timedelta(days=7)
_MAX_LIFETIME = timedelta(days=30)


# Spec 19.2 / CLAUDE.md §5 rule 10: every query filters by tenant_id, even
# though each client is a separate deployment. Never use db.get() here — a
# primary-key lookup bypasses the tenant filter.
def _tenant_conversation(conversation_id: uuid.UUID):
    return select(Conversation).where(Conversation.id == conversation_id, Conversation.tenant_id == _settings.tenant_id)


async def get_conversation_by_id(db: AsyncSession, conversation_id: uuid.UUID) -> Conversation | None:
    result = await db.execute(_tenant_conversation(conversation_id))
    return result.scalar_one_or_none()


async def get_conversation_by_session_id(db: AsyncSession, session_id: str) -> Conversation | None:
    """Lookup-only (unlike get_or_create_conversation) — for callers like
    the spec 16.1 data-deletion endpoint that must 404 on an unknown
    session_id rather than silently creating a fresh conversation for it."""
    result = await db.execute(
        select(Conversation).where(Conversation.session_id == session_id, Conversation.tenant_id == _settings.tenant_id)
    )
    return result.scalar_one_or_none()


async def get_or_create_conversation(db: AsyncSession, session_id: str, customer_id: str | None = None) -> Conversation:
    conversation = await get_conversation_by_session_id(db, session_id)
    if conversation is not None:
        return conversation

    conversation = Conversation(session_id=session_id, customer_id=customer_id, tenant_id=_settings.tenant_id)
    db.add(conversation)
    await db.commit()
    await db.refresh(conversation)
    metrics.conversations_total.labels(status=conversation.status.value).inc()
    return conversation


async def get_messages(db: AsyncSession, conversation_id: uuid.UUID) -> list[Message]:
    # Phase 17 (spec 20.3): filter by tenant_id for defence-in-depth
    # (conversation is already tenant-scoped, but messages carry their own key).
    result = await db.execute(
        select(Message)
        .where(Message.conversation_id == conversation_id, Message.tenant_id == _settings.tenant_id)
        .order_by(Message.created_at)
    )
    return list(result.scalars().all())


async def count_messages(db: AsyncSession, conversation_id: uuid.UUID) -> int:
    """User + assistant messages stored for one conversation (spec 9.1)."""
    result = await db.execute(
        select(func.count())
        .select_from(Message)
        .where(Message.conversation_id == conversation_id, Message.tenant_id == _settings.tenant_id)
    )
    return int(result.scalar_one())


async def add_message(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    role: str,
    content: str,
    agent: str | None = None,
    metadata: dict | None = None,
) -> Message:
    message = Message(
        conversation_id=conversation_id,
        tenant_id=_settings.tenant_id,
        role=role,
        content=content,
        agent=agent,
        metadata_=metadata,
    )
    db.add(message)
    await db.commit()
    await db.refresh(message)
    return message


async def update_conversation(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    *,
    status: ConversationStatus | None = None,
    detected_language: str | None = None,
) -> None:
    conversation = await get_conversation_by_id(db, conversation_id)
    if conversation is None:
        return
    # An escalated conversation stays ESCALATED while the customer keeps
    # chatting (spec 7.3: the chat remains usable after escalation).
    keep_escalated = status == ConversationStatus.WAITING_FOR_USER and (
        conversation.status == ConversationStatus.ESCALATED
    )
    if status is not None and not keep_escalated:
        conversation.status = status
        metrics.conversations_total.labels(status=status.value).inc()
    if detected_language is not None:
        conversation.detected_language = detected_language
    await db.commit()


async def mark_escalated(db: AsyncSession, conversation_id: uuid.UUID) -> None:
    conversation = await get_conversation_by_id(db, conversation_id)
    if conversation is None:
        return
    conversation.status = ConversationStatus.ESCALATED
    conversation.escalated_at = datetime.now(UTC)
    await db.commit()
    metrics.conversations_total.labels(status=ConversationStatus.ESCALATED.value).inc()


async def close_stale_conversations(db: AsyncSession) -> int:
    """Spec 11.1: mark stale ACTIVE/WAITING_FOR_USER conversations CLOSED —
    either past their inactivity threshold (24h anonymous / 7d authenticated,
    measured from updated_at) or past the 30-day absolute max lifetime
    (measured from created_at) regardless of activity. Run periodically by
    backend.services.session_cleanup_service, never inline in the request
    path. Returns the number of conversations closed.
    """
    now = datetime.now(UTC)
    anonymous_cutoff = now - _ANONYMOUS_INACTIVITY
    authenticated_cutoff = now - _AUTHENTICATED_INACTIVITY
    lifetime_cutoff = now - _MAX_LIFETIME

    open_statuses = (ConversationStatus.ACTIVE, ConversationStatus.WAITING_FOR_USER)

    result = await db.execute(
        update(Conversation)
        .where(
            Conversation.tenant_id == _settings.tenant_id,
            Conversation.status.in_(open_statuses),
            (
                (Conversation.customer_id.is_(None) & (Conversation.updated_at < anonymous_cutoff))
                | (Conversation.customer_id.is_not(None) & (Conversation.updated_at < authenticated_cutoff))
                | (Conversation.created_at < lifetime_cutoff)
            ),
        )
        .values(status=ConversationStatus.CLOSED)
    )
    await db.commit()
    closed_count = result.rowcount or 0
    if closed_count:
        metrics.conversations_total.labels(status=ConversationStatus.CLOSED.value).inc(closed_count)
    return closed_count


async def soft_delete_old_messages(db: AsyncSession, cutoff: datetime) -> int:
    """Spec 16.1: messages older than RETENTION_MESSAGES_DAYS are
    soft-deleted — content nullified, row (and metadata) kept for
    analytics. Returns the number of messages soft-deleted."""
    result = await db.execute(
        update(Message)
        .where(Message.tenant_id == _settings.tenant_id, Message.created_at < cutoff, Message.is_deleted.is_(False))
        .values(is_deleted=True, content=None)
    )
    await db.commit()
    return result.rowcount or 0


async def hard_delete_old_tickets(db: AsyncSession, cutoff: datetime) -> int:
    """Spec 16.1: tickets older than RETENTION_TICKETS_DAYS are archived
    then hard-deleted. This MVP has no separate archive store, so the
    "archived" step is the ticket's own row existing (with its full
    history) for the whole 1-year window up to this point — hard-delete
    is what actually runs. Returns the number of tickets deleted."""
    from sqlalchemy import delete as sa_delete

    result = await db.execute(
        sa_delete(Ticket).where(Ticket.tenant_id == _settings.tenant_id, Ticket.created_at < cutoff)
    )
    await db.commit()
    return result.rowcount or 0


async def delete_conversation_data(db: AsyncSession, conversation_id: uuid.UUID) -> int:
    """Spec 16.1 data-deletion request: deletes all conversation content
    for one conversation (soft-deletes every message, same shape as
    routine retention) — processed synchronously and immediately, well
    within the spec's 72-hour SLA. Returns the number of messages deleted."""
    result = await db.execute(
        update(Message)
        .where(
            Message.tenant_id == _settings.tenant_id,
            Message.conversation_id == conversation_id,
            Message.is_deleted.is_(False),
        )
        .values(is_deleted=True, content=None)
    )
    await db.commit()
    return result.rowcount or 0


async def nullify_ticket_pii_for_conversation(db: AsyncSession, conversation_id: uuid.UUID) -> int:
    """Spec 16.1 data-deletion request: nullifies the customer's personal
    data (email, name, own-words issue) on every ticket tied to the
    conversation being deleted. Returns the number of tickets updated."""
    result = await db.execute(
        update(Ticket)
        .where(Ticket.tenant_id == _settings.tenant_id, Ticket.conversation_id == conversation_id)
        .values(customer_email=None, customer_name=None, issue_description=None)
    )
    await db.commit()
    return result.rowcount or 0


async def create_ticket(
    db: AsyncSession,
    *,
    ticket_id: str,
    conversation_id: uuid.UUID | None,
    reason: str,
    summary: str,
    priority: str,
    customer_email: str | None = None,
    customer_name: str | None = None,
    customer_language: str = "en",
    issue_description: str | None = None,
) -> Ticket:
    ticket = Ticket(
        ticket_id=ticket_id,
        tenant_id=_settings.tenant_id,
        conversation_id=conversation_id,
        reason=reason,
        summary=summary,
        priority=TicketPriority(priority),
        customer_email=customer_email,
        customer_name=customer_name,
        customer_language=customer_language,
        issue_description=issue_description,
    )
    db.add(ticket)
    await db.commit()
    await db.refresh(ticket)
    return ticket


async def get_ticket_by_ticket_id(db: AsyncSession, ticket_id: str) -> Ticket | None:
    result = await db.execute(
        select(Ticket).where(Ticket.ticket_id == ticket_id, Ticket.tenant_id == _settings.tenant_id)
    )
    return result.scalar_one_or_none()


async def update_team_notification(
    db: AsyncSession,
    ticket_uuid: uuid.UUID,
    *,
    email_status: DeliveryStatus | None,
    slack_status: DeliveryStatus | None,
    overall: DeliveryStatus,
    increment_retry: bool,
) -> None:
    """Spec 17.3: per-channel + overall team notification outcome."""
    values: dict = {
        "team_email_status": email_status,
        "team_slack_status": slack_status,
        "team_notification_status": overall,
    }
    if increment_retry:
        values["notification_retry_count"] = Ticket.notification_retry_count + 1
    await db.execute(
        update(Ticket).where(Ticket.id == ticket_uuid, Ticket.tenant_id == _settings.tenant_id).values(**values)
    )
    await db.commit()


async def list_tickets_needing_notification_retry(db: AsyncSession, *, max_retries: int) -> list[Ticket]:
    """Spec 17.3 reconciliation: tickets whose team notification (any
    channel) or customer confirmation FAILED and haven't exhausted their
    retry budget yet."""
    result = await db.execute(
        select(Ticket).where(
            Ticket.tenant_id == _settings.tenant_id,
            (Ticket.team_notification_status == DeliveryStatus.FAILED)
            | (Ticket.customer_email_status == DeliveryStatus.FAILED),
            Ticket.notification_retry_count < max_retries,
        )
    )
    return list(result.scalars().all())


async def list_tickets(db: AsyncSession, status: TicketStatus | None = None) -> list[Ticket]:
    query = select(Ticket).where(Ticket.tenant_id == _settings.tenant_id).order_by(Ticket.created_at.desc())
    if status is not None:
        query = query.where(Ticket.status == status)
    result = await db.execute(query)
    return list(result.scalars().all())


async def upsert_llm_usage(
    db: AsyncSession,
    *,
    day: date,
    provider: str,
    model: str,
    succeeded: bool,
    input_tokens: int,
    output_tokens: int,
) -> None:
    """Spec 6.1.1: add one model call to the (tenant, day, provider, model)
    row, creating it if needed — a single atomic INSERT … ON CONFLICT."""
    now = datetime.now(UTC)
    insert_stmt = pg_insert(LlmUsageDaily).values(
        id=uuid.uuid4(),
        tenant_id=_settings.tenant_id,
        day=day,
        provider=provider,
        model=model,
        requests=1,
        failures=0 if succeeded else 1,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        created_at=now,
        updated_at=now,
    )
    table = LlmUsageDaily.__table__
    stmt = insert_stmt.on_conflict_do_update(
        constraint="uq_llm_usage_daily_key",
        set_={
            "requests": table.c.requests + 1,
            "failures": table.c.failures + (0 if succeeded else 1),
            "input_tokens": table.c.input_tokens + input_tokens,
            "output_tokens": table.c.output_tokens + output_tokens,
            "updated_at": now,
        },
        where=table.c.tenant_id == _settings.tenant_id,
    )
    await db.execute(stmt)
    await db.commit()


async def list_llm_usage(db: AsyncSession, day: date) -> list[LlmUsageDaily]:
    result = await db.execute(
        select(LlmUsageDaily)
        .where(LlmUsageDaily.tenant_id == _settings.tenant_id, LlmUsageDaily.day == day)
        .order_by(LlmUsageDaily.provider)
    )
    return list(result.scalars().all())


# --- Tickets v2 (chunk 20.2): used inside the ticket service's transaction,
# so these flush but never commit.

OPEN_TICKET_STATUSES = (TicketStatus.OPEN, TicketStatus.ASSIGNED, TicketStatus.IN_PROGRESS)


async def get_open_ticket_for_conversation(db: AsyncSession, conversation_id: uuid.UUID) -> Ticket | None:
    result = await db.execute(
        select(Ticket)
        .where(
            Ticket.tenant_id == _settings.tenant_id,
            Ticket.conversation_id == conversation_id,
            Ticket.status.in_(OPEN_TICKET_STATUSES),
        )
        .order_by(Ticket.created_at.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def get_latest_ticket_for_conversation(db: AsyncSession, conversation_id: uuid.UUID) -> Ticket | None:
    result = await db.execute(
        select(Ticket)
        .where(Ticket.tenant_id == _settings.tenant_id, Ticket.conversation_id == conversation_id)
        .order_by(Ticket.created_at.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def insert_ticket(
    db: AsyncSession,
    *,
    ticket_id: str,
    conversation_id: uuid.UUID | None,
    customer_email: str,
    customer_name: str | None,
    customer_language: str,
    issue_description: str,
    summary: str,
    reason: str,
    priority: TicketPriority,
) -> Ticket:
    ticket = Ticket(
        ticket_id=ticket_id,
        tenant_id=_settings.tenant_id,
        conversation_id=conversation_id,
        customer_email=customer_email,
        customer_name=customer_name,
        customer_language=customer_language,
        issue_description=issue_description,
        summary=summary,
        reason=reason,
        priority=priority,
        status=TicketStatus.OPEN,
    )
    db.add(ticket)
    await db.flush()
    await db.refresh(ticket)
    return ticket


async def set_conversation_escalated(db: AsyncSession, conversation_id: uuid.UUID) -> None:
    await db.execute(
        update(Conversation)
        .where(Conversation.id == conversation_id, Conversation.tenant_id == _settings.tenant_id)
        .values(status=ConversationStatus.ESCALATED, escalated_at=datetime.now(UTC))
    )


async def increment_notification_retry(db: AsyncSession, ticket_uuid: uuid.UUID) -> None:
    await db.execute(
        update(Ticket)
        .where(Ticket.id == ticket_uuid, Ticket.tenant_id == _settings.tenant_id)
        .values(notification_retry_count=Ticket.notification_retry_count + 1)
    )
    await db.commit()


async def set_customer_email_status(db: AsyncSession, ticket_uuid: uuid.UUID, status: DeliveryStatus) -> None:
    await db.execute(
        update(Ticket)
        .where(Ticket.id == ticket_uuid, Ticket.tenant_id == _settings.tenant_id)
        .values(customer_email_status=status)
    )
    await db.commit()
