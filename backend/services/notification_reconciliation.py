"""Spec 17.3 reconciliation task: every 15 minutes, resends what FAILED for
a ticket — team notification channels (email/Slack; channels already SENT
are skipped) and the customer confirmation — up to MAX_RECONCILIATION_RETRIES
passes per ticket.
Started as a FastAPI background task via asyncio.create_task() on startup
(see backend/main.py) — not a separate worker process, per MVP scope.
"""

import asyncio
import logging

from backend.db import repository
from backend.db.connection import AsyncSessionLocal
from backend.db.models import DeliveryStatus, Ticket
from backend.db.repository import list_tickets_needing_notification_retry
from backend.notifications.customer import send_customer_confirmation
from backend.notifications.team import MAX_RECONCILIATION_RETRIES, notify_team

logger = logging.getLogger(__name__)

RECONCILIATION_INTERVAL_SECONDS = 15 * 60  # 15 minutes


async def retry_ticket_notifications(ticket: Ticket) -> bool:
    """One reconciliation attempt for one ticket. Returns True when nothing
    is left FAILED; otherwise counts one retry."""
    still_failed = False
    if ticket.team_notification_status == DeliveryStatus.FAILED:
        team_result = await notify_team(ticket, count_retry=False)
        still_failed |= team_result.overall == DeliveryStatus.FAILED
    if ticket.customer_email_status == DeliveryStatus.FAILED and ticket.customer_email:
        still_failed |= await send_customer_confirmation(ticket) == DeliveryStatus.FAILED
    if still_failed:
        async with AsyncSessionLocal() as db:
            await repository.increment_notification_retry(db, ticket.id)
    return not still_failed


async def run_periodic_reconciliation() -> None:
    """Loops for the process lifetime; never raises out (a single failed
    pass must not kill the background task or the server). Sleeps first for
    the same reason as backend.services.session_cleanup_service: the shared
    DB engine's connection pool binds to whichever event loop first uses it,
    and a short-lived ASGI app instance (e.g. a test's TestClient) must never
    race a real query against its own ephemeral loop."""
    while True:
        await asyncio.sleep(RECONCILIATION_INTERVAL_SECONDS)
        try:
            async with AsyncSessionLocal() as db:
                tickets = await list_tickets_needing_notification_retry(db, max_retries=MAX_RECONCILIATION_RETRIES)
            if not tickets:
                logger.info("Notification reconciliation: no failed tickets to retry")
                continue
            logger.info("Notification reconciliation: retrying %d failed ticket(s)", len(tickets))
            for ticket in tickets:
                await retry_ticket_notifications(ticket)
        except Exception:
            logger.exception("Notification reconciliation pass failed — will retry next interval")
