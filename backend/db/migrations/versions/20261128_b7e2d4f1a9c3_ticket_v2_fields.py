"""ticket_v2_fields (spec 11.1, chunk 20.1)

Adds: number (sequence, unique; existing rows numbered by created_at),
customer_email, customer_name, customer_language, issue_description,
customer_email_status, updated_at, resolved_at, and indexes for the
dashboard filters (status, priority, customer_language, assigned_to,
created_at). Changes: priority → enum ticket_priority (low/normal/high/
urgent; unknown v1 values become 'normal'); assigned_to free text → nullable
UUID (FK to staff_users is added in 21.1); notification_status renamed to
team_notification_status as enum delivery_status (v1 NULL → PENDING).

DESTRUCTIVE:
- customer_reference is dropped after copying values that are email
  addresses into customer_email (non-email references are lost).
- v1 free-text assigned_to values are discarded (cannot become staff UUIDs).
downgrade() restores customer_reference from customer_email (truncated to
64 chars) and assigned_to as text (values lost), and drops the new columns.

Revision ID: b7e2d4f1a9c3
Revises: a1f3c9e2b7d4
Create Date: 2026-11-28 13:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b7e2d4f1a9c3"
down_revision: str | None = "a1f3c9e2b7d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PRIORITY = postgresql.ENUM("low", "normal", "high", "urgent", name="ticket_priority", create_type=False)
_DELIVERY = postgresql.ENUM("PENDING", "SENT", "FAILED", name="delivery_status", create_type=False)
_EMAIL_REGEX = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


def upgrade() -> None:
    bind = op.get_bind()
    _PRIORITY.create(bind, checkfirst=True)
    _DELIVERY.create(bind, checkfirst=True)

    # number: sequence, backfilled in creation order, then unique + NOT NULL.
    op.execute("CREATE SEQUENCE IF NOT EXISTS ticket_number_seq")
    op.add_column("tickets", sa.Column("number", sa.Integer(), nullable=True))
    op.execute(
        "UPDATE tickets SET number = numbered.n FROM ("
        " SELECT id, nextval('ticket_number_seq') AS n FROM ("
        "  SELECT id FROM tickets ORDER BY created_at, id) ordered) numbered"
        " WHERE tickets.id = numbered.id"
    )
    op.alter_column("tickets", "number", nullable=False, server_default=sa.text("nextval('ticket_number_seq')"))
    op.execute("ALTER SEQUENCE ticket_number_seq OWNED BY tickets.number")
    op.create_index(op.f("ix_tickets_number"), "tickets", ["number"], unique=True)

    # Customer fields.
    op.add_column("tickets", sa.Column("customer_email", sa.Text(), nullable=True))
    op.add_column("tickets", sa.Column("customer_name", sa.Text(), nullable=True))
    op.add_column("tickets", sa.Column("customer_language", sa.String(length=16), nullable=False, server_default="en"))
    op.add_column("tickets", sa.Column("issue_description", sa.Text(), nullable=True))
    op.execute(
        f"UPDATE tickets SET customer_email = lower(customer_reference) WHERE customer_reference ~ '{_EMAIL_REGEX}'"
    )
    op.execute("UPDATE tickets SET issue_description = summary WHERE issue_description IS NULL")
    op.drop_column("tickets", "customer_reference")  # DESTRUCTIVE (see docstring)

    # priority: text → enum.
    op.execute(
        "UPDATE tickets SET priority = 'normal' WHERE lower(priority) NOT IN ('low', 'normal', 'high', 'urgent')"
    )
    op.alter_column(
        "tickets",
        "priority",
        type_=_PRIORITY,
        postgresql_using="lower(priority)::ticket_priority",
        server_default="normal",
    )

    # assigned_to: free text → UUID (values discarded; DESTRUCTIVE).
    op.execute("UPDATE tickets SET assigned_to = NULL")
    op.alter_column("tickets", "assigned_to", type_=postgresql.UUID(as_uuid=True), postgresql_using="NULL::uuid")

    # Delivery statuses.
    op.add_column("tickets", sa.Column("customer_email_status", _DELIVERY, nullable=False, server_default="PENDING"))
    op.alter_column("tickets", "notification_status", new_column_name="team_notification_status")
    op.execute(
        "UPDATE tickets SET team_notification_status = 'PENDING' "
        "WHERE team_notification_status IS NULL OR team_notification_status NOT IN ('PENDING', 'SENT', 'FAILED')"
    )
    op.alter_column(
        "tickets",
        "team_notification_status",
        type_=_DELIVERY,
        postgresql_using="team_notification_status::delivery_status",
        nullable=False,
        server_default="PENDING",
    )

    # Timestamps.
    op.add_column(
        "tickets",
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.execute("UPDATE tickets SET updated_at = created_at")
    op.add_column("tickets", sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True))

    # Dashboard filter indexes.
    for column in ("status", "priority", "customer_language", "assigned_to", "created_at"):
        op.create_index(op.f(f"ix_tickets_{column}"), "tickets", [column], unique=False)


def downgrade() -> None:
    for column in ("status", "priority", "customer_language", "assigned_to", "created_at"):
        op.drop_index(op.f(f"ix_tickets_{column}"), table_name="tickets")

    op.drop_column("tickets", "resolved_at")
    op.drop_column("tickets", "updated_at")

    op.alter_column(
        "tickets",
        "team_notification_status",
        type_=sa.String(length=16),
        postgresql_using="team_notification_status::text",
        nullable=True,
        server_default=None,
    )
    op.execute("UPDATE tickets SET team_notification_status = NULL WHERE team_notification_status = 'PENDING'")
    op.alter_column("tickets", "team_notification_status", new_column_name="notification_status")
    op.drop_column("tickets", "customer_email_status")

    op.alter_column("tickets", "assigned_to", type_=sa.String(length=64), postgresql_using="assigned_to::text")
    op.alter_column(
        "tickets", "priority", type_=sa.String(length=16), postgresql_using="priority::text", server_default=None
    )

    op.add_column("tickets", sa.Column("customer_reference", sa.String(length=64), nullable=True))
    op.execute("UPDATE tickets SET customer_reference = left(customer_email, 64) WHERE customer_email IS NOT NULL")
    op.drop_column("tickets", "issue_description")
    op.drop_column("tickets", "customer_language")
    op.drop_column("tickets", "customer_name")
    op.drop_column("tickets", "customer_email")

    op.drop_index(op.f("ix_tickets_number"), table_name="tickets")
    op.drop_column("tickets", "number")
    op.execute("DROP SEQUENCE IF EXISTS ticket_number_seq")

    bind = op.get_bind()
    _DELIVERY.drop(bind, checkfirst=True)
    _PRIORITY.drop(bind, checkfirst=True)
