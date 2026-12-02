"""Chunk 19.7 (spec 19.2, CLAUDE.md §5 rule 10): every repository function
filters by tenant_id. Each public async function in backend.db.repository
is run against a recording session; every statement it executes must have
tenant_id in its WHERE clause, every row it inserts must carry the current
tenant_id, and nothing may use session.get() (a primary-key lookup that
bypasses the tenant filter)."""

import inspect
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.dml import Insert

from backend.config import get_settings
from backend.db import repository, staff_conversation_repository, staff_repository, staff_ticket_repository
from backend.db.models import StaffRole
from backend.db.staff_conversation_repository import ConversationFilters
from backend.db.staff_ticket_repository import TicketFilters

settings = get_settings()


class _Result:
    rowcount = 0

    def scalar_one_or_none(self) -> None:
        return None

    def scalar_one(self) -> int:
        return 0

    def scalars(self) -> "_Result":
        return self

    def all(self) -> list:
        return []


class RecordingSession:
    def __init__(self) -> None:
        self.statements: list[Any] = []
        self.added: list[Any] = []

    async def execute(self, statement: Any, *_args: Any, **_kwargs: Any) -> _Result:
        self.statements.append(statement)
        return _Result()

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        return None

    async def flush(self) -> None:
        return None

    async def refresh(self, obj: Any) -> None:
        """Apply scalar column defaults, as a real INSERT + refresh would."""
        for attr in sa_inspect(obj).mapper.column_attrs:
            column = attr.columns[0]
            default = column.default
            if getattr(obj, attr.key) is None and default is not None and default.is_scalar:
                setattr(obj, attr.key, default.arg)

    async def get(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("session.get() bypasses the tenant_id filter")


_ARGUMENTS: dict[str, Any] = {
    "conversation_id": uuid.uuid4(),
    "session_id": "session-1",
    "customer_id": None,
    "role": "user",
    "content": "hello",
    "cutoff": datetime(2026, 1, 1, tzinfo=UTC),
    "ticket_id": "TKT-1",
    "status": "SENT",
    "reason": "r",
    "summary": "s",
    "priority": "normal",
    "max_retries": 3,
    "day": datetime(2026, 1, 1, tzinfo=UTC).date(),
    "provider": "gemini-paid",
    "model": "gemini-flash-latest",
    "succeeded": True,
    "input_tokens": 10,
    "output_tokens": 5,
    "customer_email": "a@example.com",
    "customer_name": None,
    "customer_language": "en",
    "issue_description": "issue",
    "ticket_uuid": uuid.uuid4(),
    "email_status": None,
    "slack_status": None,
    "overall": "SENT",
    "increment_retry": True,
    "staff_user_id": uuid.uuid4(),
    "email": "Agent@Example.com",
    "name": "Agent",
    "password_hash": "$argon2id$placeholder",
    "when": datetime(2026, 1, 1, tzinfo=UTC),
    "now": datetime(2026, 1, 1, tzinfo=UTC),
    "expires_at": datetime(2026, 1, 1, tzinfo=UTC),
    "token_hash": "0" * 64,
    # Every filter set, so each optional WHERE branch is compiled and checked.
    "filters": TicketFilters(
        status=None,
        priority=None,
        language="ur",
        assignee=uuid.uuid4(),
        q="T-000142",
        created_from=datetime(2026, 1, 1, tzinfo=UTC),
        created_to=datetime(2026, 2, 1, tzinfo=UTC),
    ),
    "sort": "-created_at",
    "offset": 0,
    "limit": 25,
    "staff_ids": {uuid.uuid4()},
    "event_type": "note_added",
    "actor_id": None,
    "author_id": uuid.uuid4(),
    "body": "note",
    "conversation_ids": [uuid.uuid4()],
}
# Parameters whose test value depends on the function (messages vs staff "role").
_PER_FUNCTION: dict[str, dict[str, Any]] = {
    "create_staff_user": {"role": StaffRole.AGENT},
    "list_conversations_page": {
        "filters": ConversationFilters(
            status=None,
            language="ar",
            escalated=True,
            created_from=datetime(2026, 1, 1, tzinfo=UTC),
            created_to=datetime(2026, 2, 1, tzinfo=UTC),
        )
    },
    "set_conversation_status": {"status": "RESOLVED"},
}
_MODULES = (repository, staff_repository, staff_ticket_repository, staff_conversation_repository)


def _repository_functions() -> list[tuple[str, Any]]:
    return [
        (f"{module.__name__.rsplit('.', 1)[-1]}.{name}", fn)
        for module in _MODULES
        for name, fn in inspect.getmembers(module, inspect.iscoroutinefunction)
        if not name.startswith("_") and fn.__module__ == module.__name__
    ]


def _call_kwargs(fn: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {}
    for name, param in inspect.signature(fn).parameters.items():
        if name == "db":
            continue
        if param.default is not inspect.Parameter.empty:
            continue
        overrides = _PER_FUNCTION.get(fn.__name__, {})
        assert name in overrides or name in _ARGUMENTS, f"add a test value for parameter {name!r} of {fn.__name__}"
        kwargs[name] = overrides.get(name, _ARGUMENTS.get(name))
    return kwargs


def _where_sql(statement: Any) -> str:
    if isinstance(statement, Insert):
        # Upserts: the inserted row and the ON CONFLICT … WHERE carry tenant_id.
        sql = str(statement.compile(dialect=postgresql.dialect()))
        assert "ON CONFLICT" not in sql or "WHERE llm_usage_daily.tenant_id" in sql, sql
        return sql
    where = getattr(statement, "whereclause", None)
    assert where is not None, f"statement has no WHERE clause: {statement}"
    return str(where.compile(dialect=postgresql.dialect()))


def test_every_repository_function_is_covered() -> None:
    names = {name for name, _ in _repository_functions()}
    assert {
        "repository.get_conversation_by_id",
        "repository.get_messages",
        "repository.list_tickets",
        "repository.create_ticket",
        "staff_repository.get_staff_user_by_id",
        "staff_repository.create_staff_user",
    } <= names


@pytest.mark.asyncio
@pytest.mark.parametrize("name,fn", _repository_functions(), ids=[n for n, _ in _repository_functions()])
async def test_repository_function_filters_by_tenant_id(name: str, fn: Any) -> None:
    db = RecordingSession()
    await fn(db, **_call_kwargs(fn))

    assert db.statements or db.added, f"{name} touched the database neither via execute nor add"
    for statement in db.statements:
        assert "tenant_id" in _where_sql(statement), f"{name}: query without tenant_id filter: {statement}"
    for row in db.added:
        assert row.tenant_id == settings.tenant_id, f"{name}: inserted row without the current tenant_id"
