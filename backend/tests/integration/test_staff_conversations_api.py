"""Chunk 21.4 against real Postgres: staff conversation list (date,
language, message count, status, escalated, linked tickets, 👎 null until
24.6; filters + pagination) and detail (transcript + linked ticket)."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.db import repository
from backend.db.models import Conversation, ConversationStatus
from backend.tests.integration.staff_world import World, engine_for_test


def _conversation(w: World, lang: str, *, messages: int, escalated: bool = False, days_ago: int = 0) -> uuid.UUID:
    async def create() -> uuid.UUID:
        engine = engine_for_test()
        async with async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)() as db:
            conversation = await repository.get_or_create_conversation(db, f"s-{uuid.uuid4()}")
            for i in range(messages):
                await repository.add_message(db, conversation.id, "user" if i % 2 == 0 else "assistant", f"m{i}")
            row = await db.get(Conversation, conversation.id)
            assert row is not None
            row.detected_language = lang
            row.created_at = datetime.now(UTC) - timedelta(days=days_ago)
            if escalated:
                row.status = ConversationStatus.ESCALATED
                row.escalated_at = datetime.now(UTC)
            await db.commit()
            result = conversation.id
        await engine.dispose()
        return result

    return w.run(create)


def test_conversations_require_staff(world: World):
    assert world.client.get("/api/staff/conversations").status_code == 401


def test_list_shows_counts_status_and_filters(world: World):
    world.login_as(world.staff())
    lang = f"q{world.tag[:6]}"
    plain = _conversation(world, lang, messages=3, days_ago=2)
    escalated = _conversation(world, lang, messages=1, escalated=True)

    page = world.client.get("/api/staff/conversations", params={"language": lang}).json()
    assert page["total"] == 2 and page["page_size"] == 25
    by_id = {item["id"]: item for item in page["items"]}
    assert by_id[str(plain)]["message_count"] == 3 and by_id[str(plain)]["escalated"] is False
    assert by_id[str(escalated)]["escalated"] is True and by_id[str(escalated)]["status"] == "ESCALATED"
    assert by_id[str(plain)]["thumbs_down"] is None and by_id[str(plain)]["language"] == lang
    assert [i["id"] for i in page["items"]] == [str(escalated), str(plain)]  # newest first

    only_escalated = world.client.get("/api/staff/conversations", params={"language": lang, "escalated": "true"}).json()
    assert [i["id"] for i in only_escalated["items"]] == [str(escalated)]
    not_escalated = world.client.get("/api/staff/conversations", params={"language": lang, "escalated": "false"})
    assert [i["id"] for i in not_escalated.json()["items"]] == [str(plain)]
    old_day = (datetime.now(UTC) - timedelta(days=2)).date().isoformat()
    by_date = world.client.get("/api/staff/conversations", params={"language": lang, "from": old_day, "to": old_day})
    assert [i["id"] for i in by_date.json()["items"]] == [str(plain)]
    paged = world.client.get("/api/staff/conversations", params={"language": lang, "page_size": 1, "page": 2})
    assert [i["id"] for i in paged.json()["items"]] == [str(plain)]
    assert world.client.get("/api/staff/conversations", params={"sort": "nope"}).status_code == 422


def test_detail_has_transcript_and_linked_ticket(world: World):
    world.login_as(world.staff())
    ticket_id, conversation_id = world.ticket()
    list_item = world.client.get(f"/api/staff/conversations/{conversation_id}").json()
    assert [m["role"] for m in list_item["transcript"]] == ["user", "assistant"]
    assert list_item["message_count"] == 2
    assert [t["id"] for t in list_item["tickets"]] == [str(ticket_id)]
    assert list_item["tickets"][0]["number"].startswith("T-")


def test_unknown_conversation_is_404(world: World):
    world.login_as(world.staff())
    response = world.client.get(f"/api/staff/conversations/{uuid.uuid4()}")
    assert response.status_code == 404 and response.json()["error"]["code"] == "CONVERSATION_NOT_FOUND"
