"""Chunk 21.3 against real Postgres: staff ticket list (filters, search,
pagination, sort), detail (ticket + transcript + notes + events), PATCH
(status / priority / assignee -> audit rows; RESOLVED/CLOSED sync the
conversation), notes, resend confirmation, delete customer data (admin)."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from backend.api.staff import tickets as tickets_api
from backend.db.models import ConversationStatus, StaffRole, Ticket, TicketPriority
from backend.tests.integration.staff_world import CSRF, LANG, World


def _list(world: World, **params: Any) -> dict:
    response = world.client.get("/api/staff/tickets", params={"language": LANG, "q": world.tag, **params})
    assert response.status_code == 200, response.text
    return response.json()


# --- list --------------------------------------------------------------------------------


def test_list_requires_staff(world: World):
    assert world.client.get("/api/staff/tickets").status_code == 401


def test_list_pagination_sort_and_shape(world: World):
    world.login_as(world.staff())
    ids = [world.ticket(minutes_ago=m)[0] for m in (30, 20, 10)]
    page1 = _list(world, page_size=2)
    assert page1["total"] == 3 and page1["page"] == 1 and page1["page_size"] == 2
    assert [item["id"] for item in page1["items"]] == [str(ids[2]), str(ids[1])]  # newest first
    page2 = _list(world, page_size=2, page=2)
    assert [item["id"] for item in page2["items"]] == [str(ids[0])]
    oldest_first = _list(world, sort="created_at")
    assert oldest_first["items"][0]["id"] == str(ids[0])
    item = page1["items"][0]
    assert item["number"].startswith("T-") and item["customer_language"] == LANG
    assert "password_hash" not in str(page1)


def test_list_default_page_size_is_25_and_max_100(world: World):
    world.login_as(world.staff())
    assert _list(world)["page_size"] == 25
    assert world.client.get("/api/staff/tickets", params={"page_size": 101}).status_code == 422
    assert world.client.get("/api/staff/tickets", params={"sort": "drop table"}).status_code == 422


def test_list_filters_by_status_priority_assignee_and_dates(world: World):
    agent = world.staff()
    world.login_as(agent)
    urgent, _ = world.ticket(priority=TicketPriority.URGENT)
    normal, _ = world.ticket(minutes_ago=60 * 24 * 3)
    world.client.patch(f"/api/staff/tickets/{urgent}", json={"assigned_to": str(agent[0])}, headers=CSRF)

    assert [i["id"] for i in _list(world, priority="urgent")["items"]] == [str(urgent)]
    assert [i["id"] for i in _list(world, status="ASSIGNED")["items"]] == [str(urgent)]
    assert [i["id"] for i in _list(world, assignee="me")["items"]] == [str(urgent)]
    assert [i["id"] for i in _list(world, assignee=str(agent[0]))["items"]] == [str(urgent)]
    assert [i["id"] for i in _list(world, assignee="unassigned")["items"]] == [str(normal)]
    today = datetime.now(UTC).date()
    assert [i["id"] for i in _list(world, **{"from": today.isoformat()})["items"]] == [str(urgent)]
    old_day = (today - timedelta(days=3)).isoformat()
    assert [i["id"] for i in _list(world, **{"from": old_day, "to": old_day})["items"]] == [str(normal)]
    assert world.client.get("/api/staff/tickets", params={"assignee": "nobody"}).status_code == 422


def test_search_by_number_email_and_name(world: World):
    world.login_as(world.staff())
    ticket_id, _ = world.ticket(name=f"Zainab {world.tag}")
    number = world.ticket_row(ticket_id).display_number
    found = world.client.get("/api/staff/tickets", params={"q": number}).json()
    assert str(ticket_id) in [i["id"] for i in found["items"]]
    assert [i["id"] for i in _list(world, q=f"Zainab {world.tag}")["items"]] == [str(ticket_id)]
    # LIKE wildcards are literal, not "match everything".
    assert world.client.get("/api/staff/tickets", params={"q": "%", "language": LANG}).json()["total"] == 0


# --- detail / patch / notes ---------------------------------------------------------------


def test_detail_contains_transcript_notes_and_events(world: World):
    agent = world.staff()
    world.login_as(agent)
    ticket_id, _ = world.ticket()
    world.client.post(f"/api/staff/tickets/{ticket_id}/notes", json={"body": "Called courier"}, headers=CSRF)
    detail = world.client.get(f"/api/staff/tickets/{ticket_id}").json()
    assert [m["role"] for m in detail["transcript"]] == ["user", "assistant"]
    assert detail["transcript"][0]["content"] == "Mera parcel toota hua aaya"
    assert detail["notes"][0]["body"] == "Called courier" and detail["notes"][0]["author_name"] == f"Staff {world.tag}"
    assert [e["event_type"] for e in detail["events"]] == ["note_added"]
    assert detail["issue_description"] == f"parcel damaged {world.tag}"


def test_unknown_ticket_is_404(world: World):
    world.login_as(world.staff())
    response = world.client.get(f"/api/staff/tickets/{uuid.uuid4()}")
    assert response.status_code == 404 and response.json()["error"]["code"] == "TICKET_NOT_FOUND"


def test_patch_writes_audit_rows_and_syncs_conversation(world: World):
    agent = world.staff()
    world.login_as(agent)
    ticket_id, conversation_id = world.ticket()

    assign = world.client.patch(f"/api/staff/tickets/{ticket_id}", json={"assigned_to": str(agent[0])}, headers=CSRF)
    assert assign.status_code == 200 and assign.json()["status"] == "ASSIGNED"
    world.client.patch(f"/api/staff/tickets/{ticket_id}", json={"priority": "high"}, headers=CSRF)
    resolved = world.client.patch(f"/api/staff/tickets/{ticket_id}", json={"status": "RESOLVED"}, headers=CSRF)
    assert resolved.json()["status"] == "RESOLVED"
    assert world.ticket_row(ticket_id).resolved_at is not None
    assert world.conversation_status(conversation_id) == ConversationStatus.RESOLVED

    events = world.client.get(f"/api/staff/tickets/{ticket_id}").json()["events"]
    assert [(e["event_type"], e["old_value"], e["new_value"]) for e in events] == [
        ("assigned", None, str(agent[0])),
        ("status_changed", "OPEN", "ASSIGNED"),
        ("priority_changed", "normal", "high"),
        ("status_changed", "ASSIGNED", "RESOLVED"),
    ]
    assert all(e["actor_id"] == str(agent[0]) and e["actor_name"] == f"Staff {world.tag}" for e in events)

    closed = world.client.patch(f"/api/staff/tickets/{ticket_id}", json={"status": "CLOSED"}, headers=CSRF)
    assert closed.status_code == 200
    assert world.conversation_status(conversation_id) == ConversationStatus.CLOSED
    world.client.patch(f"/api/staff/tickets/{ticket_id}", json={"status": "IN_PROGRESS"}, headers=CSRF)
    assert world.conversation_status(conversation_id) == ConversationStatus.ESCALATED
    assert world.ticket_row(ticket_id).resolved_at is None


def test_unassigning_returns_ticket_to_open_and_noop_writes_no_event(world: World):
    agent = world.staff()
    world.login_as(agent)
    ticket_id, _ = world.ticket()
    world.client.patch(f"/api/staff/tickets/{ticket_id}", json={"assigned_to": str(agent[0])}, headers=CSRF)
    world.client.patch(f"/api/staff/tickets/{ticket_id}", json={"priority": "normal"}, headers=CSRF)  # unchanged
    unassigned = world.client.patch(f"/api/staff/tickets/{ticket_id}", json={"assigned_to": None}, headers=CSRF)
    assert unassigned.json()["status"] == "OPEN"
    events = [e["event_type"] for e in world.client.get(f"/api/staff/tickets/{ticket_id}").json()["events"]]
    assert events == ["assigned", "status_changed", "assigned", "status_changed"]


def test_assigning_to_unknown_or_inactive_staff_is_refused(world: World):
    world.login_as(world.staff())
    ticket_id, _ = world.ticket()
    inactive = world.staff(active=False)
    for target in (str(uuid.uuid4()), str(inactive[0])):
        response = world.client.patch(f"/api/staff/tickets/{ticket_id}", json={"assigned_to": target}, headers=CSRF)
        assert response.status_code == 422 and response.json()["error"]["code"] == "INVALID_ASSIGNEE"
    assert world.client.get(f"/api/staff/tickets/{ticket_id}").json()["events"] == []


def test_patch_rejects_unknown_fields_and_needs_csrf(world: World):
    world.login_as(world.staff())
    ticket_id, _ = world.ticket()
    assert world.client.patch(f"/api/staff/tickets/{ticket_id}", json={"status": "RESOLVED"}).status_code == 403
    bad = world.client.patch(f"/api/staff/tickets/{ticket_id}", json={"customer_email": "x@y.z"}, headers=CSRF)
    assert bad.status_code == 422


def test_empty_note_is_refused(world: World):
    world.login_as(world.staff())
    ticket_id, _ = world.ticket()
    assert (
        world.client.post(f"/api/staff/tickets/{ticket_id}/notes", json={"body": "   "}, headers=CSRF).status_code
        == 422
    )


# --- resend / delete customer data ------------------------------------------------------------


def test_resend_confirmation_queues_the_fixed_template_send(world: World, monkeypatch: pytest.MonkeyPatch):
    sent: list[tuple[uuid.UUID, uuid.UUID | None]] = []

    async def fake_send(ticket: Ticket, *, actor_id: uuid.UUID | None = None) -> None:
        sent.append((ticket.id, actor_id))

    monkeypatch.setattr(tickets_api, "send_customer_confirmation", fake_send)
    agent = world.staff()
    world.login_as(agent)
    ticket_id, _ = world.ticket()
    response = world.client.post(f"/api/staff/tickets/{ticket_id}/resend-confirmation", headers=CSRF)
    assert response.status_code == 202 and response.json() == {"status": "queued"}
    assert sent == [(ticket_id, agent[0])]


def test_agent_cannot_delete_customer_data(world: World):
    world.login_as(world.staff(StaffRole.AGENT))
    ticket_id, _ = world.ticket()
    response = world.client.delete(f"/api/staff/tickets/{ticket_id}/customer-data", headers=CSRF)
    assert response.status_code == 403


def test_admin_deletes_customer_data_and_it_is_audited(world: World, monkeypatch: pytest.MonkeyPatch):
    admin = world.staff(StaffRole.ADMIN)
    world.login_as(admin)
    ticket_id, _ = world.ticket()
    response = world.client.delete(f"/api/staff/tickets/{ticket_id}/customer-data", headers=CSRF)
    assert response.status_code == 200 and response.json() == {"status": "deleted", "messages_erased": 2}
    detail = world.client.get(f"/api/staff/tickets/{ticket_id}").json()
    assert detail["customer_email"] is None and detail["customer_name"] is None and detail["issue_description"] is None
    assert all(m["content"] is None and m["is_deleted"] for m in detail["transcript"])
    assert detail["summary"] == f"Damaged parcel {world.tag}"  # staff summary kept
    assert detail["events"][-1]["event_type"] == "customer_data_deleted"
    assert detail["events"][-1]["actor_id"] == str(admin[0])

    async def no_send(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("must not send without an email")

    monkeypatch.setattr(tickets_api, "send_customer_confirmation", no_send)
    resend = world.client.post(f"/api/staff/tickets/{ticket_id}/resend-confirmation", headers=CSRF)
    assert resend.status_code == 409
