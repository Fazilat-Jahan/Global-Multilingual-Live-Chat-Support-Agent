"""Chunk 20.1: ticket model v2 fields (spec 11.1)."""

from backend.db.models import DeliveryStatus, Ticket, TicketPriority, TicketStatus, format_ticket_number


def test_ticket_number_display_format():
    assert format_ticket_number(142) == "T-000142"
    assert format_ticket_number(1_234_567) == "T-1234567"
    assert Ticket(number=7).display_number == "T-000007"


def test_enum_values_match_spec():
    assert [p.value for p in TicketPriority] == ["low", "normal", "high", "urgent"]
    assert [s.value for s in DeliveryStatus] == ["PENDING", "SENT", "FAILED"]
    assert [s.value for s in TicketStatus] == ["OPEN", "ASSIGNED", "IN_PROGRESS", "RESOLVED", "CLOSED"]


def test_ticket_has_v2_columns_and_no_v1_reference():
    columns = set(Ticket.__table__.columns.keys())
    assert {
        "number",
        "customer_email",
        "customer_name",
        "customer_language",
        "issue_description",
        "customer_email_status",
        "team_notification_status",
        "assigned_to",
        "resolved_at",
        "updated_at",
    } <= columns
    assert "customer_reference" not in columns and "notification_status" not in columns
    assert str(Ticket.__table__.c.assigned_to.type) == "UUID"
