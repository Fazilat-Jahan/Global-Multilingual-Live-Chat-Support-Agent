"""staff_users_notes_events (spec 4.2, 11.1, chunk 21.1)

Adds staff_users, password_reset_tokens, ticket_notes and ticket_events, and
the foreign key tickets.assigned_to -> staff_users.id (ON DELETE SET NULL).

Before the FK is added, any tickets.assigned_to value is cleared: until now
it was a free UUID that no code path set (20.1 migrated it to NULL), and no
staff user can exist yet for it to point at. Downgrade is destructive: it
drops all four tables (staff accounts, reset tokens, notes and the audit
log) and the FK; tickets.assigned_to stays as a plain nullable UUID.

Revision ID: d5e9f2a3b8c1
Revises: c4d8e1f7a2b6
Create Date: 2026-12-01 10:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d5e9f2a3b8c1"
down_revision: str | None = "c4d8e1f7a2b6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ROLE = postgresql.ENUM("admin", "agent", name="staff_role", create_type=False)
_ASSIGNED_FK = "fk_tickets_assigned_to_staff_users"


def _timestamp(name: str, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _tenant() -> sa.Column:
    return sa.Column("tenant_id", sa.String(length=64), nullable=False, server_default="default")


def upgrade() -> None:
    _ROLE.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "staff_users",
        sa.Column("id", sa.UUID(), primary_key=True),
        _tenant(),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("role", _ROLE, nullable=False, server_default="agent"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        _timestamp("last_login_at", nullable=True),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.UniqueConstraint("tenant_id", "email", name="uq_staff_users_tenant_email"),
    )
    op.create_index("ix_staff_users_tenant_id", "staff_users", ["tenant_id"])

    op.create_table(
        "password_reset_tokens",
        sa.Column("id", sa.UUID(), primary_key=True),
        _tenant(),
        sa.Column("staff_user_id", sa.UUID(), sa.ForeignKey("staff_users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False, unique=True),
        _timestamp("expires_at"),
        _timestamp("used_at", nullable=True),
        _timestamp("created_at"),
    )
    op.create_index("ix_password_reset_tokens_tenant_id", "password_reset_tokens", ["tenant_id"])
    op.create_index("ix_password_reset_tokens_staff_user_id", "password_reset_tokens", ["staff_user_id"])

    op.create_table(
        "ticket_notes",
        sa.Column("id", sa.UUID(), primary_key=True),
        _tenant(),
        sa.Column("ticket_id", sa.UUID(), sa.ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False),
        sa.Column("author_id", sa.UUID(), sa.ForeignKey("staff_users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        _timestamp("created_at"),
    )
    op.create_index("ix_ticket_notes_tenant_id", "ticket_notes", ["tenant_id"])
    op.create_index("ix_ticket_notes_ticket_id", "ticket_notes", ["ticket_id"])

    op.create_table(
        "ticket_events",
        sa.Column("id", sa.UUID(), primary_key=True),
        _tenant(),
        sa.Column("ticket_id", sa.UUID(), sa.ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False),
        sa.Column("actor_id", sa.UUID(), sa.ForeignKey("staff_users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("old_value", sa.Text(), nullable=True),
        sa.Column("new_value", sa.Text(), nullable=True),
        _timestamp("created_at"),
    )
    op.create_index("ix_ticket_events_tenant_id", "ticket_events", ["tenant_id"])
    op.create_index("ix_ticket_events_ticket_id", "ticket_events", ["ticket_id"])
    op.create_index("ix_ticket_events_created_at", "ticket_events", ["created_at"])

    op.execute("UPDATE tickets SET assigned_to = NULL WHERE assigned_to IS NOT NULL")
    op.create_foreign_key(_ASSIGNED_FK, "tickets", "staff_users", ["assigned_to"], ["id"], ondelete="SET NULL")


def downgrade() -> None:
    """Destructive: drops staff accounts, reset tokens, notes and the audit
    log. tickets.assigned_to keeps its values but loses the FK."""
    op.drop_constraint(_ASSIGNED_FK, "tickets", type_="foreignkey")
    op.drop_table("ticket_events")
    op.drop_table("ticket_notes")
    op.drop_table("password_reset_tokens")
    op.drop_table("staff_users")
    _ROLE.drop(op.get_bind(), checkfirst=True)
