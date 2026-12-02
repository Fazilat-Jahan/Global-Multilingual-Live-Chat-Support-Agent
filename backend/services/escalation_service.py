"""After-commit notifications for a new ticket (spec 7.3 step 9-10).

Both run as background tasks so a chat turn never waits on SMTP/Slack, and
failures never block the ticket or the reply: the customer confirmation
(17.2) and the team notification (17.3; reconciliation resends failed
channels).
"""

import asyncio
import logging

from backend.db.models import Ticket

logger = logging.getLogger(__name__)

_notification_tasks: set[asyncio.Task[object]] = set()


def schedule_ticket_notifications(ticket: Ticket) -> None:
    from backend.notifications.customer import send_customer_confirmation
    from backend.notifications.team import notify_team

    loop = asyncio.get_running_loop()
    for coro in (send_customer_confirmation(ticket), notify_team(ticket)):
        task = loop.create_task(coro)
        _notification_tasks.add(task)
        task.add_done_callback(_notification_tasks.discard)
