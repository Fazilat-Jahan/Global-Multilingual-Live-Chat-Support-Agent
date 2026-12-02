"""Phase 20 gate criterion: SMTP down → ticket still created and the chat
tool still answers, email statuses FAILED; later a reconciliation pass
delivers the customer confirmation and the team email. Real Postgres +
Redis; a local aiosmtpd server stands in for Brevo."""

import json
import socket
import uuid
from typing import Any

import pytest
from agents.tool_context import ToolContext
from aiosmtpd.controller import Controller

from backend.db import repository
from backend.db.connection import AsyncSessionLocal, engine
from backend.db.models import DeliveryStatus
from backend.guardrails import tools as guardrail_tools
from backend.guardrails.context import SupportContext
from backend.notifications import email as email_module
from backend.notifications import team
from backend.notifications.customer import send_customer_confirmation
from backend.services import escalation_service, notification_reconciliation
from backend.tools.support_tools import create_support_ticket


class _Collector:
    def __init__(self) -> None:
        self.recipients: list[list[str]] = []

    async def handle_DATA(self, server: Any, session: Any, envelope: Any) -> str:
        self.recipients.append(list(envelope.rcpt_tos))
        return "250 OK"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def smtp_settings(monkeypatch: pytest.MonkeyPatch) -> int:
    settings = email_module.get_settings()
    port = _free_port()
    for name, value in {
        "smtp_host": "127.0.0.1",
        "smtp_port": port,
        "smtp_user": "",  # local fake server: no auth
        "smtp_password": "",
        "email_from_address": "support@acme.example",
        "escalation_email_to": "ops@acme.example",
        "slack_webhook_url": "",
        "email_check_deliverability": False,
    }.items():
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(guardrail_tools.get_settings(), "email_check_deliverability", False)
    # No auth configured locally, so treat host + from address as "configured".
    monkeypatch.setattr(email_module, "smtp_configured", lambda: True)

    async def no_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr(email_module, "_sleep", no_sleep)
    return port


@pytest.fixture(autouse=True)
async def _dispose_engine_after():
    yield
    await engine.dispose()


@pytest.mark.asyncio
async def test_smtp_down_then_reconciliation_delivers(smtp_settings: int, monkeypatch: pytest.MonkeyPatch):
    # Run the after-commit sends inline so the test can observe them.
    scheduled: list[Any] = []
    monkeypatch.setattr(escalation_service, "schedule_ticket_notifications", scheduled.append)

    session_id = f"smtp-{uuid.uuid4()}"
    async with AsyncSessionLocal() as db:
        conversation = await repository.get_or_create_conversation(db, session_id)
    args = {
        "customer_email": f"{uuid.uuid4().hex[:8]}@example.com",
        "issue_description": "Parcel arrived damaged",
        "summary_for_staff": "Damaged parcel.",
        "customer_language": "es",
        "priority": "high",
    }
    context = SupportContext(
        session_id=session_id, conversation_id=str(conversation.id), client_ip=f"198.19.{uuid.uuid4().int % 250}.1"
    )
    tool_ctx = ToolContext(
        context=context, tool_name="create_support_ticket", tool_call_id="c1", tool_arguments=json.dumps(args)
    )

    # SMTP is down (nothing listening): the tool still answers with the number.
    result = await create_support_ticket.on_invoke_tool(tool_ctx, json.dumps(args))
    assert result.startswith("TICKET_CREATED: T-")
    (ticket,) = scheduled
    assert await send_customer_confirmation(ticket) == DeliveryStatus.FAILED
    assert (await team.notify_team(ticket)).overall == DeliveryStatus.FAILED

    async with AsyncSessionLocal() as db:
        pending = [
            t for t in await repository.list_tickets_needing_notification_retry(db, max_retries=3) if t.id == ticket.id
        ]
    assert len(pending) == 1
    stored = pending[0]
    assert stored.customer_email_status == DeliveryStatus.FAILED
    assert stored.team_notification_status == DeliveryStatus.FAILED

    # SMTP comes back: one reconciliation attempt delivers both emails.
    collector = _Collector()
    controller = Controller(collector, hostname="127.0.0.1", port=smtp_settings)
    controller.start()
    try:
        assert await notification_reconciliation.retry_ticket_notifications(stored)
    finally:
        controller.stop()

    assert sorted(r[0] for r in collector.recipients) == sorted([args["customer_email"], "ops@acme.example"])
    async with AsyncSessionLocal() as db:
        remaining = [
            t for t in await repository.list_tickets_needing_notification_retry(db, max_retries=3) if t.id == ticket.id
        ]
    assert remaining == []
