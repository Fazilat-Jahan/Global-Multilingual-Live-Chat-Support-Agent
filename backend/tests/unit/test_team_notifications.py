"""Chunk 20.6 (spec 17.3): team email (comma-separated recipients) + Slack
Block Kit with dashboard deep link; per-channel status; partial and total
failure; reconciliation resends only failed channels."""

import uuid
from typing import Any

import pytest

from backend.db.models import DeliveryStatus, Ticket, TicketPriority
from backend.notifications import team
from backend.notifications.email import OutgoingEmail
from backend.services import notification_reconciliation


def _ticket(**overrides: Any) -> Ticket:
    values: dict[str, Any] = {
        "id": uuid.UUID("11111111-2222-3333-4444-555555555555"),
        "number": 142,
        "priority": TicketPriority.HIGH,
        "customer_language": "ur",
        "customer_email": "ada@example.com",
        "customer_name": "Ada <script>",
        "summary": "Customer received a damaged parcel.",
        "issue_description": "Mera parcel <b>toota</b> hua aaya",
        "team_email_status": None,
        "team_slack_status": None,
    }
    values.update(overrides)
    return Ticket(**values)


@pytest.fixture
def configured(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = team.get_settings()
    monkeypatch.setattr(settings, "dashboard_url", "https://chat.acme.example/")
    monkeypatch.setattr(settings, "escalation_email_to", "ops@acme.example, lead@acme.example ,")
    monkeypatch.setattr(settings, "slack_webhook_url", "https://hooks.slack.example/T000")
    monkeypatch.setattr(settings, "business_name", "Acme")


class Recorder:
    def __init__(self, email_ok: bool = True, slack_ok: bool = True) -> None:
        self.email_ok = email_ok
        self.slack_ok = slack_ok
        self.emails: list[OutgoingEmail] = []
        self.slacks: list[Ticket] = []
        self.updates: list[dict[str, Any]] = []


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    rec = Recorder()

    async def fake_email(email: OutgoingEmail, *, label: str) -> bool:
        rec.emails.append(email)
        return rec.email_ok

    async def fake_slack(ticket: Ticket) -> bool:
        rec.slacks.append(ticket)
        return rec.slack_ok

    class _Session:
        async def __aenter__(self) -> "_Session":
            return self

        async def __aexit__(self, *exc: Any) -> None:
            return None

    async def fake_update(_db: Any, _ticket_id: Any, **values: Any) -> None:
        rec.updates.append(values)

    monkeypatch.setattr(team, "send_email", fake_email)
    monkeypatch.setattr(team, "send_slack", fake_slack)
    monkeypatch.setattr(team, "AsyncSessionLocal", lambda: _Session())
    monkeypatch.setattr(team.repository, "update_team_notification", fake_update)
    return rec


def test_dashboard_link_and_recipients(configured):
    assert team.dashboard_link(_ticket()) == (
        "https://chat.acme.example/dashboard/tickets/11111111-2222-3333-4444-555555555555"
    )
    assert team.team_recipients() == ["ops@acme.example", "lead@acme.example"]


def test_team_email_contains_required_fields_and_escapes_customer_text(configured):
    email = team.build_team_email(_ticket())
    assert email.to == ["ops@acme.example", "lead@acme.example"]
    assert email.reply_to == "ada@example.com"
    assert "T-000142" in email.subject and "high" in email.subject
    for expected in ("T-000142", "high", "ur", "ada@example.com", "damaged parcel", "/dashboard/tickets/1111"):
        assert expected in email.body_text
    assert email.body_html is not None
    assert "<script>" not in email.body_html and "&lt;script&gt;" in email.body_html
    assert 'href="https://chat.acme.example/dashboard/tickets/11111111' in email.body_html


def test_slack_payload_is_block_kit_with_dashboard_button(configured):
    payload = team.slack_payload(_ticket())
    types = [block["type"] for block in payload["blocks"]]
    assert types == ["header", "section", "section", "actions"]
    button = payload["blocks"][3]["elements"][0]
    assert button["url"].endswith("/dashboard/tickets/11111111-2222-3333-4444-555555555555")
    fields = " ".join(f["text"] for f in payload["blocks"][1]["fields"])
    assert "ada@example.com" in fields and "&lt;script&gt;" in fields


@pytest.mark.asyncio
async def test_success_marks_both_channels_sent(configured, recorder):
    result = await team.notify_team(_ticket())
    assert (result.email, result.slack, result.overall) == (
        DeliveryStatus.SENT,
        DeliveryStatus.SENT,
        DeliveryStatus.SENT,
    )
    assert recorder.updates == [
        {
            "email_status": DeliveryStatus.SENT,
            "slack_status": DeliveryStatus.SENT,
            "overall": DeliveryStatus.SENT,
            "increment_retry": False,
        }
    ]


@pytest.mark.asyncio
async def test_partial_failure_is_failed_overall_and_reconciliation_resends_only_that_channel(configured, recorder):
    recorder.slack_ok = False
    first = await team.notify_team(_ticket())
    assert (first.email, first.slack, first.overall) == (
        DeliveryStatus.SENT,
        DeliveryStatus.FAILED,
        DeliveryStatus.FAILED,
    )
    assert recorder.updates[-1]["increment_retry"] is True

    # Reconciliation pass on the stored state: email already SENT → not resent.
    recorder.slack_ok = True
    stored = _ticket(team_email_status=DeliveryStatus.SENT, team_slack_status=DeliveryStatus.FAILED)
    second = await team.notify_team(stored)
    assert second.overall == DeliveryStatus.SENT
    assert len(recorder.emails) == 1 and len(recorder.slacks) == 2


@pytest.mark.asyncio
async def test_total_failure_then_reconciliation_resends_both(configured, recorder, monkeypatch):
    recorder.email_ok = recorder.slack_ok = False
    failed = await team.notify_team(_ticket())
    assert (failed.email, failed.slack, failed.overall) == (DeliveryStatus.FAILED,) * 3

    stored = _ticket(
        team_email_status=DeliveryStatus.FAILED,
        team_slack_status=DeliveryStatus.FAILED,
        team_notification_status=DeliveryStatus.FAILED,
        customer_email_status=DeliveryStatus.SENT,
    )
    recorder.email_ok = recorder.slack_ok = True

    async def list_failed(_db: Any, *, max_retries: int) -> list[Ticket]:
        assert max_retries == 3
        return [stored]

    sleeps: list[float] = []

    async def one_pass_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) > 1:
            raise SystemExit  # stop the loop after one pass

    class _Session:
        async def __aenter__(self) -> "_Session":
            return self

        async def __aexit__(self, *exc: Any) -> None:
            return None

    monkeypatch.setattr(notification_reconciliation, "list_tickets_needing_notification_retry", list_failed)
    monkeypatch.setattr(notification_reconciliation, "AsyncSessionLocal", lambda: _Session())
    monkeypatch.setattr(notification_reconciliation.asyncio, "sleep", one_pass_sleep)
    with pytest.raises(SystemExit):
        await notification_reconciliation.run_periodic_reconciliation()

    assert sleeps[0] == notification_reconciliation.RECONCILIATION_INTERVAL_SECONDS
    assert len(recorder.emails) == 2 and len(recorder.slacks) == 2
    assert recorder.updates[-1]["overall"] == DeliveryStatus.SENT


@pytest.mark.asyncio
async def test_unconfigured_channels_are_null_and_overall_failed(recorder, monkeypatch):
    settings = team.get_settings()
    monkeypatch.setattr(settings, "escalation_email_to", "")
    monkeypatch.setattr(settings, "slack_webhook_url", "")
    result = await team.notify_team(_ticket())
    assert (result.email, result.slack, result.overall) == (None, None, DeliveryStatus.FAILED)
    assert recorder.emails == [] and recorder.slacks == []


@pytest.mark.asyncio
async def test_only_email_configured_counts_as_sent(recorder, monkeypatch):
    settings = team.get_settings()
    monkeypatch.setattr(settings, "escalation_email_to", "ops@acme.example")
    monkeypatch.setattr(settings, "slack_webhook_url", "")
    result = await team.notify_team(_ticket())
    assert (result.email, result.slack, result.overall) == (DeliveryStatus.SENT, None, DeliveryStatus.SENT)


@pytest.mark.asyncio
async def test_send_slack_posts_payload_with_retries(configured, monkeypatch):
    import httpx

    posts: list[dict] = []
    responses = iter([500, 200])

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        posts.append(json.loads(request.content))
        return httpx.Response(next(responses))

    transport = httpx.MockTransport(handler)
    real_client = httpx.AsyncClient

    def client_factory(**kwargs: Any) -> httpx.AsyncClient:
        return real_client(transport=transport, **kwargs)

    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(team.httpx, "AsyncClient", client_factory)
    monkeypatch.setattr(team, "_sleep", fake_sleep)
    assert await team.send_slack(_ticket())
    assert len(posts) == 2 and sleeps == [2.0]
    assert posts[0]["blocks"][0]["type"] == "header"
