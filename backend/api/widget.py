"""Public widget endpoints (spec 6.1.1, 20.3).

POST /api/widget/fallback-ticket: the deterministic ticket form shown when
every LLM provider is down. Acts for a visitor, so it requires that
visitor's session token (`Authorization: Bearer <token>`, CLAUDE.md §5 rule
15); the ticket is attached to that session's conversation. Same
validation, abuse limits and emails as the create_support_ticket tool.
"""

import logging

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from backend.auth.authentication import validate_session_token
from backend.config import get_settings
from backend.guardrails.ticket_input import InvalidEmail, MissingIssue
from backend.services import escalation_service, ticket_service
from backend.services.ticket_service import TicketOutcome

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/widget", tags=["widget"])

RATE_LIMIT_RETRY_AFTER_SECONDS = 3600


class FallbackTicketRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=128)
    email: str = Field(min_length=1, max_length=254)
    issue: str = Field(min_length=1, max_length=2000)
    language: str = Field(default="en", max_length=16)


def _error(
    status: int, code: str, message: str, headers: dict[str, str] | None = None, **extra: object
) -> JSONResponse:
    return JSONResponse(
        status_code=status, content={"error": {"code": code, "message": message, **extra}}, headers=headers
    )


def _session_authorized(session_id: str, authorization: str | None) -> bool:
    settings = get_settings()
    if not settings.session_secret and not settings.is_production:
        return True  # local dev without SESSION_SECRET, same rule as the WebSocket (G5)
    token = authorization.removeprefix("Bearer ").strip() if authorization else None
    return validate_session_token(session_id, token)


@router.post("/fallback-ticket")
async def create_fallback_ticket(
    body: FallbackTicketRequest, request: Request, authorization: str | None = Header(default=None)
) -> JSONResponse:
    if not _session_authorized(body.session_id, authorization):
        return _error(401, "UNAUTHORIZED", "Your chat session has expired. Please reload the chat.")
    try:
        result = await ticket_service.create_from_fallback_form(
            session_id=body.session_id,
            email=body.email,
            issue=body.issue,
            language=body.language,
            client_ip=request.client.host if request.client else None,
        )
    except InvalidEmail:
        return _error(422, "TICKET_INVALID_EMAIL", "Please check your email address.")
    except MissingIssue:
        return _error(422, "TICKET_MISSING_ISSUE", "Please describe your issue.")
    except Exception:
        logger.exception("fallback_ticket_failed")
        return _error(500, "TICKET_ERROR", "We couldn't create your request right now. Please try again shortly.")

    if result.outcome == TicketOutcome.CREATED and result.ticket is not None:
        escalation_service.schedule_ticket_notifications(result.ticket)
        return JSONResponse(status_code=201, content={"status": "created", "ticket_number": result.display_number})
    if result.outcome == TicketOutcome.ALREADY_EXISTS:
        return JSONResponse(
            status_code=200, content={"status": "already_exists", "ticket_number": result.display_number}
        )
    return _error(
        429,
        "TICKET_RATE_LIMITED",
        "You already have a request with our team.",
        headers={"Retry-After": str(RATE_LIMIT_RETRY_AFTER_SECONDS)},
        ticket_number=result.display_number,
    )
