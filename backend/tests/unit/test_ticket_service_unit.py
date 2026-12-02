"""Chunk 20.2: ticket_service decision logic without Postgres (fake session,
fake repository, rate limits with Redis down → in-memory fallback)."""

import uuid
from typing import Any

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from backend.db.models import Ticket, TicketPriority, TicketStatus
from backend.services import rate_limit_service, ticket_service
from backend.services.ticket_service import TicketOutcome, TicketRequest


class FakeSession:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    async def __aenter__(self) -> "FakeSession":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    def begin(self) -> "FakeTransaction":
        return FakeTransaction(self.log)

    def add(self, row: Any) -> None:
        self.log.append(f"event:{row.event_type.value}")


class FakeTransaction:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    async def __aenter__(self) -> None:
        self.log.append("begin")

    async def __aexit__(self, exc_type: Any, *exc: Any) -> None:
        self.log.append("rollback" if exc_type else "commit")


class DownRedis:
    def __getattr__(self, _name: str):
        async def _fail(*_a: Any, **_k: Any) -> None:
            raise RedisConnectionError("down")

        return _fail


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {"open": None, "latest": None, "log": [], "inserted": []}

    async def get_open(_db: Any, _cid: uuid.UUID) -> Ticket | None:
        return state["open"]

    async def get_latest(_db: Any, _cid: uuid.UUID) -> Ticket | None:
        return state["latest"]

    async def insert(_db: Any, **fields: Any) -> Ticket:
        state["log"].append("insert")
        ticket = Ticket(number=100 + len(state["inserted"]), status=TicketStatus.OPEN, **fields)
        state["inserted"].append(ticket)
        return ticket

    async def escalate(_db: Any, _cid: uuid.UUID) -> None:
        state["log"].append("escalate")

    monkeypatch.setattr(ticket_service, "AsyncSessionLocal", lambda: FakeSession(state["log"]))
    monkeypatch.setattr(ticket_service.repository, "get_open_ticket_for_conversation", get_open)
    monkeypatch.setattr(ticket_service.repository, "get_latest_ticket_for_conversation", get_latest)
    monkeypatch.setattr(ticket_service.repository, "insert_ticket", insert)
    monkeypatch.setattr(ticket_service.repository, "set_conversation_escalated", escalate)
    monkeypatch.setattr(rate_limit_service, "get_redis_client", lambda: DownRedis())
    rate_limit_service.reset_memory_fallback()
    yield state
    rate_limit_service.reset_memory_fallback()


def request(**overrides: Any) -> TicketRequest:
    values: dict[str, Any] = {
        "session_id": f"s-{uuid.uuid4()}",
        "conversation_id": uuid.uuid4(),
        "customer_email": "ada@example.com",
        "issue_description": "Broken item",
        "summary_for_staff": "Damaged item.",
        "customer_language": "en",
        "priority": TicketPriority.HIGH,
        "client_ip": "203.0.113.9",
    }
    values.update(overrides)
    return TicketRequest(**values)


@pytest.mark.asyncio
async def test_creates_ticket_and_escalates_in_one_transaction(env):
    result = await ticket_service.create_ticket(request())
    assert result.outcome == TicketOutcome.CREATED
    assert result.display_number == "T-000100"
    # The `created` audit row is written inside the creation transaction.
    assert env["log"] == ["begin", "insert", "event:created", "escalate", "commit"]
    inserted = env["inserted"][0]
    assert inserted.ticket_id.startswith("TCK-") and inserted.priority == TicketPriority.HIGH


@pytest.mark.asyncio
async def test_without_conversation_nothing_is_escalated(env):
    result = await ticket_service.create_ticket(request(conversation_id=None))
    assert result.outcome == TicketOutcome.CREATED
    assert "escalate" not in env["log"]


@pytest.mark.asyncio
async def test_duplicate_returns_open_ticket_without_counting_limits(env):
    env["open"] = Ticket(number=7, status=TicketStatus.ASSIGNED)
    req = request()
    for _ in range(5):
        result = await ticket_service.create_ticket(req)
        assert (result.outcome, result.display_number) == (TicketOutcome.ALREADY_EXISTS, "T-000007")
    assert env["log"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "vary,limit,allowed",
    [("conversation", "session", 2), ("email", "email", 3), ("ip", "ip", 5)],
)
async def test_each_limit_still_applies_with_redis_down(env, vary: str, limit: str, allowed: int):
    session_id = f"s-{uuid.uuid4()}"
    outcomes = []
    for i in range(allowed + 1):
        kwargs: dict[str, Any] = {"session_id": session_id if vary != "ip" else f"s-{i}-{uuid.uuid4()}"}
        if vary == "conversation":
            kwargs["customer_email"] = f"u{i}@example.com"
            kwargs["client_ip"] = f"198.51.100.{i}"
        elif vary == "email":
            kwargs["session_id"] = f"s-{i}-{uuid.uuid4()}"
            kwargs["client_ip"] = f"198.51.100.{i}"
        else:
            kwargs["customer_email"] = f"v{i}@example.com"
        outcomes.append(await ticket_service.create_ticket(request(**kwargs)))
    assert [o.outcome for o in outcomes[:allowed]] == [TicketOutcome.CREATED] * allowed
    assert outcomes[allowed].outcome == TicketOutcome.RATE_LIMITED
    assert outcomes[allowed].limit == limit


@pytest.mark.asyncio
async def test_rate_limited_result_includes_latest_ticket(env):
    env["latest"] = Ticket(number=55, status=TicketStatus.RESOLVED)
    session_id = f"s-{uuid.uuid4()}"
    for i in range(2):
        await ticket_service.create_ticket(request(session_id=session_id, customer_email=f"w{i}@example.com"))
    limited = await ticket_service.create_ticket(request(session_id=session_id, customer_email="w9@example.com"))
    assert (limited.outcome, limited.display_number) == (TicketOutcome.RATE_LIMITED, "T-000055")


def test_result_without_ticket_has_no_number():
    assert ticket_service.TicketResult(TicketOutcome.RATE_LIMITED).display_number is None
