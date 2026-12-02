"""ticket_team_channel_status (spec 17.3, chunk 20.6)

Adds per-channel team notification status (team_email_status,
team_slack_status; NULL = channel not configured). Additive only.

Revision ID: c4d8e1f7a2b6
Revises: b7e2d4f1a9c3
Create Date: 2026-11-28 15:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c4d8e1f7a2b6"
down_revision: str | None = "b7e2d4f1a9c3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DELIVERY = postgresql.ENUM("PENDING", "SENT", "FAILED", name="delivery_status", create_type=False)


def upgrade() -> None:
    op.add_column("tickets", sa.Column("team_email_status", _DELIVERY, nullable=True))
    op.add_column("tickets", sa.Column("team_slack_status", _DELIVERY, nullable=True))


def downgrade() -> None:
    """Destructive: drops the per-channel status columns (overall
    team_notification_status is kept)."""
    op.drop_column("tickets", "team_slack_status")
    op.drop_column("tickets", "team_email_status")
