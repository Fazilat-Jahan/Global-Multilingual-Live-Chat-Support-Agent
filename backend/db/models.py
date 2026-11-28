import enum
import uuid
from datetime import UTC, date, datetime

from sqlalchemy import JSON, BigInteger, Date, DateTime, ForeignKey, Integer, Sequence, String, Text, UniqueConstraint
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class ConversationStatus(str, enum.Enum):
    ACTIVE = "ACTIVE"
    WAITING_FOR_USER = "WAITING_FOR_USER"
    WAITING_FOR_HUMAN = "WAITING_FOR_HUMAN"
    ESCALATED = "ESCALATED"
    RESOLVED = "RESOLVED"
    CLOSED = "CLOSED"


class TicketStatus(str, enum.Enum):
    OPEN = "OPEN"
    ASSIGNED = "ASSIGNED"
    IN_PROGRESS = "IN_PROGRESS"
    RESOLVED = "RESOLVED"
    CLOSED = "CLOSED"


class TicketPriority(str, enum.Enum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


class DeliveryStatus(str, enum.Enum):
    """Spec 11.1: customer_email_status / team_notification_status."""

    PENDING = "PENDING"
    SENT = "SENT"
    FAILED = "FAILED"


def format_ticket_number(number: int) -> str:
    """Spec 11.1: ticket numbers are displayed as T-000142."""
    return f"T-{number:06d}"


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    session_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    customer_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Light tenant isolation (Phase 8): a discriminator so a DB shared by
    # multiple clients later can't cross-contaminate their conversations.
    tenant_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    status: Mapped[ConversationStatus] = mapped_column(
        SAEnum(ConversationStatus, name="conversation_status"), default=ConversationStatus.ACTIVE
    )
    detected_language: Mapped[str | None] = mapped_column(String(8), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)
    escalated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan", order_by="Message.created_at"
    )


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("conversations.id"), index=True)
    # Phase 17 (spec 20.3): tenant_id on every table for row-level isolation.
    tenant_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    role: Mapped[str] = mapped_column(String(16))
    # Nullable so spec 16.1 retention can nullify content while keeping the
    # row (and its metadata) for analytics — every write path still sets it.
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    agent: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    # Mapped attribute is named metadata_ because DeclarativeBase reserves
    # `.metadata` for the schema MetaData object; the DB column is "metadata".
    metadata_: Mapped[dict | None] = mapped_column("metadata", JSON, nullable=True)
    # Spec 16.1 retention: past RETENTION_MESSAGES_DAYS, content is
    # nullified and is_deleted flips true — the row itself (and its
    # metadata) is kept for analytics, per spec's "soft-deleted" wording.
    is_deleted: Mapped[bool] = mapped_column(default=False, index=True)

    conversation: Mapped["Conversation"] = relationship(back_populates="messages")


ticket_number_seq = Sequence("ticket_number_seq")


class Ticket(Base):
    """Spec 11.1 (v2.0). customer_email is required by the ticket service;
    the column stays nullable for v1 rows that never had one (expand phase)."""

    __tablename__ = "tickets"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    number: Mapped[int] = mapped_column(
        Integer, ticket_number_seq, server_default=ticket_number_seq.next_value(), unique=True, index=True
    )
    # v1 identifier (TCK-xxxxxxxx), kept until the code moves to `number` (20.3).
    ticket_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    tenant_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conversations.id"), nullable=True, index=True
    )
    status: Mapped[TicketStatus] = mapped_column(
        SAEnum(TicketStatus, name="ticket_status"), default=TicketStatus.OPEN, index=True
    )
    priority: Mapped[TicketPriority] = mapped_column(
        SAEnum(TicketPriority, name="ticket_priority", values_callable=lambda e: [m.value for m in e]),
        default=TicketPriority.NORMAL,
        index=True,
    )
    customer_email: Mapped[str | None] = mapped_column(Text, nullable=True)
    customer_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    customer_language: Mapped[str] = mapped_column(String(16), default="en", index=True)
    issue_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(String(256))
    # FK to staff_users is added in 21.1 when that table exists.
    assigned_to: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True, index=True)
    customer_email_status: Mapped[DeliveryStatus] = mapped_column(
        SAEnum(DeliveryStatus, name="delivery_status"), default=DeliveryStatus.PENDING
    )
    # Spec 17.1/17.3: SENT once a team channel delivered, FAILED if none did;
    # notification_reconciliation retries FAILED up to notification_retry_count == 3.
    team_notification_status: Mapped[DeliveryStatus] = mapped_column(
        SAEnum(DeliveryStatus, name="delivery_status"), default=DeliveryStatus.PENDING
    )
    # Spec 17.3 per-channel delivery: NULL = channel not configured.
    team_email_status: Mapped[DeliveryStatus | None] = mapped_column(
        SAEnum(DeliveryStatus, name="delivery_status"), nullable=True
    )
    team_slack_status: Mapped[DeliveryStatus | None] = mapped_column(
        SAEnum(DeliveryStatus, name="delivery_status"), nullable=True
    )
    notification_retry_count: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    @property
    def display_number(self) -> str:
        return format_ticket_number(self.number)


class KnowledgeDocument(Base):
    """Phase 16 (spec 18.2): tracks ingested KB document checksums so
    incremental re-ingestion can skip unchanged files."""

    __tablename__ = "knowledge_documents"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    document_id: Mapped[str] = mapped_column(String(128), index=True)
    tenant_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    file_path: Mapped[str] = mapped_column(String(512))
    checksum: Mapped[str] = mapped_column(String(64))  # SHA-256 hex digest
    chunk_count: Mapped[int] = mapped_column(default=0)
    last_ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class LlmUsageDaily(Base):
    """Spec 6.1.1 / 11.1 / 15: LLM calls and tokens per provider/model per
    UTC day, upserted after every model call (dashboard usage + cost)."""

    __tablename__ = "llm_usage_daily"
    __table_args__ = (UniqueConstraint("tenant_id", "day", "provider", "model", name="uq_llm_usage_daily_key"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    provider: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(128))
    requests: Mapped[int] = mapped_column(Integer, default=0)
    failures: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    output_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)
