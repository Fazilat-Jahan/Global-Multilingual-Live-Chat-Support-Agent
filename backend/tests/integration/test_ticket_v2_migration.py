"""Chunk 20.1: the ticket_v2_fields migration converts v1 rows correctly and
its downgrade restores the v1 shape. Runs Alembic against the local test
database and always finishes back at head."""

import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text

from backend.db.connection import engine

BACKEND_DIR = Path(__file__).resolve().parents[2]
PREVIOUS = "a1f3c9e2b7d4"
THIS = "b7e2d4f1a9c3"


def _alembic(*args: str) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args], cwd=BACKEND_DIR, capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, result.stderr[-2000:]


@pytest.fixture
async def at_previous_revision():
    await engine.dispose()
    _alembic("upgrade", "head")
    _alembic("downgrade", PREVIOUS)
    try:
        yield
    finally:
        await engine.dispose()
        _alembic("upgrade", "head")


@pytest.mark.asyncio
async def test_v1_rows_are_converted_by_upgrade_and_restored_by_downgrade(at_previous_revision):
    email_id, other_id = uuid.uuid4(), uuid.uuid4()
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO tickets (id, ticket_id, tenant_id, priority, reason, summary, customer_reference,"
                " status, created_at, assigned_to, notification_status, notification_retry_count) VALUES"
                " (:a, :ta, 'default', 'HIGH', 'r', 'summary A', 'Ada@Example.com', 'OPEN',"
                "  now() - interval '2 days', 'bob', 'SENT', 0),"
                " (:b, :tb, 'default', 'weird', 'r', 'summary B', 'cust_42', 'OPEN', now(), NULL, NULL, 0)"
            ),
            {"a": email_id, "ta": f"TCK-{email_id.hex[:8]}", "b": other_id, "tb": f"TCK-{other_id.hex[:8]}"},
        )
    await engine.dispose()

    _alembic("upgrade", THIS)

    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT id, number, customer_email, priority::text, assigned_to, team_notification_status::text,"
                    " customer_email_status::text, issue_description, customer_language, updated_at IS NOT NULL"
                    " FROM tickets WHERE id IN (:a, :b)"
                ),
                {"a": email_id, "b": other_id},
            )
        ).all()
        columns = {r[0] for r in (await conn.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'tickets'"
        ))).all()}  # fmt: skip
    await engine.dispose()

    by_id = {r[0]: r for r in rows}
    a, b = by_id[email_id], by_id[other_id]
    assert a[1] < b[1]  # numbered in creation order
    assert (a[2], a[3], a[4], a[5], a[6]) == ("ada@example.com", "high", None, "SENT", "PENDING")
    assert (b[2], b[3], b[5]) == (None, "normal", "PENDING")  # non-email reference dropped
    assert a[7] == "summary A" and a[8] == "en" and a[9] is True
    assert "customer_reference" not in columns and "notification_status" not in columns

    _alembic("downgrade", PREVIOUS)
    async with engine.connect() as conn:
        restored = (
            await conn.execute(
                text("SELECT customer_reference, priority, notification_status FROM tickets WHERE id = :a"),
                {"a": email_id},
            )
        ).one()
    await engine.dispose()
    assert tuple(restored) == ("ada@example.com", "high", "SENT")

    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM tickets WHERE id IN (:a, :b)"), {"a": email_id, "b": other_id})
    await engine.dispose()
