"""add_llm_usage_daily

Spec 6.1.1 / 11.1: per-provider/model daily LLM usage. Additive only
(new table), so it is backward compatible with the previous release.

Revision ID: a1f3c9e2b7d4
Revises: c823c17d759f
Create Date: 2026-11-28 10:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a1f3c9e2b7d4"
down_revision: str | None = "c823c17d759f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "llm_usage_daily",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("requests", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failures", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("input_tokens", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "day", "provider", "model", name="uq_llm_usage_daily_key"),
    )
    op.create_index(op.f("ix_llm_usage_daily_tenant_id"), "llm_usage_daily", ["tenant_id"], unique=False)
    op.create_index(op.f("ix_llm_usage_daily_day"), "llm_usage_daily", ["day"], unique=False)


def downgrade() -> None:
    """Destructive: drops llm_usage_daily and its usage history."""
    op.drop_index(op.f("ix_llm_usage_daily_day"), table_name="llm_usage_daily")
    op.drop_index(op.f("ix_llm_usage_daily_tenant_id"), table_name="llm_usage_daily")
    op.drop_table("llm_usage_daily")
