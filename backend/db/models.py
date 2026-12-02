import enum
import uuid
from datetime import UTC, date, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Sequence,
    String,
    Text,
    UniqueConstraint,
)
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


class StaffRole(str, enum.Enum):
    """Spec 4.2: admins manage users and settings; agents work tickets."""

    ADMIN = "admin"
    AGENT = "agent"


class TicketEventType(str, enum.Enum):
    """Spec 11.1 ticket_events.event_type (the audit log)."""

    CREATED = "created"
    STATUS_CHANGED = "status_changed"
    ASSIGNED = "assigned"
    PRIORITY_CHANGED = "priority_changed"
    NOTE_ADDED = "note_added"
    EMAIL_SENT = "email_sent"
    EMAIL_FAILED = "email_failed"
    # Not in spec 11.1's list: admin erased the customer's data (spec 16.1,
    # 18.2 DELETE …/customer-data). VARCHAR column, so no migration (D-026).
    CUSTOMER_DATA_DELETED = "customer_data_deleted"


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
    assigned_to: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("staff_users.id", ondelete="SET NULL", name="fk_tickets_assigned_to_staff_users"),
        nullable=True,
        index=True,
    )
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


class StaffUser(Base):
    """Spec 4.2 / 11.1: dashboard staff. Email is stored lowercased and is
    unique per tenant. password_hash (argon2id) never leaves the backend."""

    __tablename__ = "staff_users"
    __table_args__ = (UniqueConstraint("tenant_id", "email", name="uq_staff_users_tenant_email"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    email: Mapped[str] = mapped_column(String(320))
    name: Mapped[str] = mapped_column(String(200), default="")
    password_hash: Mapped[str] = mapped_column(Text)
    role: Mapped[StaffRole] = mapped_column(
        SAEnum(StaffRole, name="staff_role", values_callable=lambda e: [m.value for m in e]),
        default=StaffRole.AGENT,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class PasswordResetToken(Base):
    """Spec 4.2: 30-minute single-use reset token. Only the SHA-256 of the
    token is stored; the raw token exists only in the email."""

    __tablename__ = "password_reset_tokens"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    staff_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("staff_users.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class TicketNote(Base):
    """Spec 11.1: internal staff notes; never sent to the customer."""

    __tablename__ = "ticket_notes"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    ticket_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tickets.id", ondelete="CASCADE"), index=True
    )
    author_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("staff_users.id", ondelete="SET NULL"), nullable=True
    )
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class TicketEvent(Base):
    """Spec 4.2 / 11.1: the audit log (who, what, when). actor_id NULL means
    the system. RETENTION_AUDIT_DAYS applies."""

    __tablename__ = "ticket_events"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    ticket_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tickets.id", ondelete="CASCADE"), index=True
    )
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("staff_users.id", ondelete="SET NULL"), nullable=True
    )
    # Stored as text (not a native PG enum) so later event types need no
    # ALTER TYPE; the Python enum still validates every write.
    event_type: Mapped[TicketEventType] = mapped_column(
        SAEnum(
            TicketEventType,
            native_enum=False,
            create_constraint=False,
            length=32,
            values_callable=lambda e: [m.value for m in e],
        )
    )
    old_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    new_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, index=True)
