"""Chunk 20.5 (spec 17.1, 17.2): SMTP transport against a local fake SMTP
server (aiosmtpd), retries, and the 7-language customer confirmation
templates."""

import json
import socket
from email import message_from_bytes
from email import policy as email_policy
from email.message import Message
from typing import Any

import pytest
from aiosmtpd.controller import Controller
from aiosmtpd.smtp import AuthResult, LoginPassword

from backend.db.models import DeliveryStatus, Ticket
from backend.notifications import customer, email, templates
from backend.notifications.email import OutgoingEmail

LANGUAGES = ["ar", "en", "es", "fr", "hi", "ur", "ur-Latn"]


# --- fake SMTP server ----------------------------------------------------------------


class _Collector:
    def __init__(self) -> None:
        self.messages: list[tuple[list[str], Message]] = []

    async def handle_DATA(self, server: Any, session: Any, envelope: Any) -> str:
        self.messages.append(
            (list(envelope.rcpt_tos), message_from_bytes(envelope.content, policy=email_policy.default))
        )
        return "250 OK"


def _authenticator(server: Any, session: Any, envelope: Any, mechanism: str, auth_data: Any) -> AuthResult:
    ok = isinstance(auth_data, LoginPassword) and auth_data.login == b"brevo-login" and auth_data.password == b"key"
    return AuthResult(success=ok)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def smtp_server(monkeypatch: pytest.MonkeyPatch):
    collector = _Collector()
    port = _free_port()
    controller = Controller(
        collector, hostname="127.0.0.1", port=port, authenticator=_authenticator, auth_require_tls=False
    )
    controller.start()
    settings = email.get_settings()
    for name, value in {
        "smtp_host": "127.0.0.1",
        "smtp_port": port,
        "smtp_user": "brevo-login",
        "smtp_password": "key",
        "email_from_address": "support@acme.example",
        "email_from_name": "Acme Support",
    }.items():
        monkeypatch.setattr(settings, name, value)
    yield collector
    controller.stop()


@pytest.fixture
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr(email, "_sleep", fake_sleep)
    return slept


@pytest.mark.asyncio
async def test_transport_delivers_multipart_message_with_reply_to(smtp_server):
    ok = await email.send_email(
        OutgoingEmail(
            to=["ada@example.com"],
            subject="Subject\r\nBcc: evil@example.com",
            body_text="plain",
            body_html="<p>html</p>",
            reply_to="help@acme.example",
        ),
        label="test",
    )
    assert ok
    ((rcpts, message),) = smtp_server.messages
    assert rcpts == ["ada@example.com"]
    assert message["From"] == "Acme Support <support@acme.example>"
    assert message["Reply-To"] == "help@acme.example"
    assert message["Bcc"] is None and "\n" not in message["Subject"]
    assert message.is_multipart()
    assert {part.get_content_type() for part in message.walk()} >= {"text/plain", "text/html"}


@pytest.mark.asyncio
async def test_transport_retries_three_times_with_backoff_then_fails(monkeypatch, no_sleep):
    settings = email.get_settings()
    monkeypatch.setattr(settings, "smtp_host", "127.0.0.1")
    monkeypatch.setattr(settings, "smtp_port", _free_port())  # nothing listening
    monkeypatch.setattr(settings, "smtp_user", "u")
    monkeypatch.setattr(settings, "smtp_password", "p")
    monkeypatch.setattr(settings, "email_from_address", "support@acme.example")
    calls: list[int] = []
    real = email._send_sync

    def counting(message: Any) -> None:
        calls.append(1)
        real(message)

    monkeypatch.setattr(email, "_send_sync", counting)
    ok = await email.send_email(OutgoingEmail(to=["a@example.com"], subject="s", body_text="t"), label="x")
    assert not ok
    assert len(calls) == 4
    assert no_sleep == [2.0, 4.0, 8.0]


@pytest.mark.asyncio
async def test_transport_skips_when_smtp_not_configured(monkeypatch):
    monkeypatch.setattr(email.get_settings(), "smtp_user", "")
    ok = await email.send_email(OutgoingEmail(to=["a@example.com"], subject="s", body_text="t"), label="x")
    assert not ok


def test_brevo_defaults():
    from backend.config import Settings

    settings = Settings(_env_file=None)
    assert (settings.smtp_host, settings.smtp_port) == ("smtp-relay.brevo.com", 587)


# --- templates ---------------------------------------------------------------------------


def _ticket(language: str, issue: str = "My parcel <b>arrived</b> broken & late") -> Ticket:
    return Ticket(number=142, customer_email="ada@example.com", customer_language=language, issue_description=issue,
                  summary="Damaged parcel.")  # fmt: skip


def test_all_seven_languages_ship_with_the_same_placeholders():
    assert templates.available_languages(customer.TEMPLATE) == LANGUAGES
    for language in LANGUAGES:
        path = templates.TEMPLATES_DIR / customer.TEMPLATE / f"{language}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        for key in ("subject", "body_text", "body_html"):
            assert "{ticket_number}" in data[key], (language, key)
        assert "{issue}" in data["body_text"] and "{issue}" in data["body_html"]
        assert "{business_name}" in data["body_text"]


@pytest.mark.parametrize("language", LANGUAGES)
def test_render_customer_confirmation_in_every_language(language: str, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(customer.get_settings(), "business_name", "Acme")
    rendered = customer.render_customer_confirmation(_ticket(language))
    assert rendered.language == language
    assert "T-000142" in rendered.subject and "Acme" in rendered.subject
    assert "T-000142" in rendered.body_text and "T-000142" in rendered.body_html
    # Customer text: raw in the text part, escaped in HTML (no injected markup).
    assert "<b>arrived</b> broken & late" in rendered.body_text
    assert "&lt;b&gt;arrived&lt;/b&gt; broken &amp; late" in rendered.body_html
    assert "<b>arrived</b>" not in rendered.body_html
    expected_dir = "rtl" if language in ("ar", "ur") else "ltr"
    assert f'dir="{expected_dir}"' in rendered.body_html


def test_unknown_language_falls_back_to_english():
    rendered = customer.render_customer_confirmation(_ticket("de"))
    assert rendered.language == "en"
    assert "Our team will reply to this email." in rendered.body_text
    assert "If you did not request this, you can ignore this email." in rendered.body_text


def test_issue_is_truncated_to_500_characters():
    rendered = customer.render_customer_confirmation(_ticket("en", issue="x" * 2000))
    assert "x" * 499 + "…" in rendered.body_text
    assert "x" * 501 not in rendered.body_text


def test_confirmation_goes_only_to_the_customer_with_reply_to(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(customer.get_settings(), "support_reply_to", "help@acme.example")
    outgoing = customer.build_customer_confirmation(_ticket("ur"))
    assert outgoing.to == ["ada@example.com"]
    assert outgoing.reply_to == "help@acme.example"


@pytest.mark.asyncio
@pytest.mark.parametrize("delivered,status", [(True, DeliveryStatus.SENT), (False, DeliveryStatus.FAILED)])
async def test_send_customer_confirmation_records_status(monkeypatch, delivered: bool, status: DeliveryStatus):
    recorded: list[DeliveryStatus] = []

    async def fake_send(_email: OutgoingEmail, *, label: str) -> bool:
        return delivered

    class _Session:
        async def __aenter__(self) -> "_Session":
            return self

        async def __aexit__(self, *exc: Any) -> None:
            return None

    async def fake_set(_db: Any, _ticket_id: Any, value: DeliveryStatus) -> None:
        recorded.append(value)

    monkeypatch.setattr(customer, "send_email", fake_send)
    monkeypatch.setattr(customer, "AsyncSessionLocal", lambda: _Session())
    monkeypatch.setattr(customer.repository, "set_customer_email_status", fake_set)
    assert await customer.send_customer_confirmation(_ticket("en")) == status
    assert recorded == [status]


@pytest.mark.asyncio
async def test_end_to_end_confirmation_through_fake_smtp(smtp_server, monkeypatch):
    async def fake_set(*_a: Any) -> None:
        return None

    class _Session:
        async def __aenter__(self) -> "_Session":
            return self

        async def __aexit__(self, *exc: Any) -> None:
            return None

    monkeypatch.setattr(customer, "AsyncSessionLocal", lambda: _Session())
    monkeypatch.setattr(customer.repository, "set_customer_email_status", fake_set)
    assert await customer.send_customer_confirmation(_ticket("ar")) == DeliveryStatus.SENT
    ((rcpts, message),) = smtp_server.messages
    assert rcpts == ["ada@example.com"]
    html_part = next(p for p in message.walk() if p.get_content_type() == "text/html")
    assert 'dir="rtl"' in str(html_part.get_payload(decode=True), "utf-8")
