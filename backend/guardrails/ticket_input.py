"""Deterministic validation and normalization of ticket input (spec 7.3
steps 1–4 and 6, spec 8). Used by the create_support_ticket tool guardrail
and tool body, and by the widget fallback form (20.7). The LLM requests;
this code decides.
"""

import asyncio
import html
import re
from dataclasses import dataclass

from email_validator import EmailNotValidError, validate_email

from backend.db.models import TicketPriority

ALLOWED_LANGUAGES = ("en", "ur", "ur-Latn", "ar", "es", "fr", "hi")
MAX_ISSUE_CHARS = 2000
MAX_SUMMARY_CHARS = 600
MAX_NAME_CHARS = 100
MAX_EMAIL_CHARS = 254
EMAIL_CHECK_TIMEOUT_SECONDS = 5.0

_TAG = re.compile(r"<[^>]*>")
# Control characters except tab and newline.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
_LANGUAGE_ALIASES = {"ur-latn": "ur-Latn", "roman-urdu": "ur-Latn", "roman urdu": "ur-Latn"}


class InvalidEmail(ValueError):
    """The customer's email failed syntax or deliverability checks."""


class MissingIssue(ValueError):
    """No issue description left after cleaning."""


@dataclass(frozen=True)
class CleanTicketInput:
    customer_email: str
    issue_description: str
    summary_for_staff: str
    customer_language: str
    priority: TicketPriority
    customer_name: str | None


def clean_text(value: object, max_chars: int) -> str:
    """Strip HTML tags and control characters, collapse runs of spaces,
    bound the length."""
    text = html.unescape(str(value or ""))
    text = _TAG.sub("", text)
    text = _CONTROL.sub("", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:max_chars].rstrip()


def normalize_language(value: object) -> str:
    raw = str(value or "").strip()
    if raw in ALLOWED_LANGUAGES:
        return raw
    lowered = raw.lower().replace("_", "-")
    if lowered in _LANGUAGE_ALIASES:
        return _LANGUAGE_ALIASES[lowered]
    return lowered if lowered in ALLOWED_LANGUAGES else "en"


def normalize_priority(value: object) -> TicketPriority:
    try:
        return TicketPriority(str(value or "").strip().lower())
    except ValueError:
        return TicketPriority.NORMAL


def _validate_email_sync(email: str, check_deliverability: bool) -> str:
    try:
        result = validate_email(email, check_deliverability=check_deliverability, timeout=EMAIL_CHECK_TIMEOUT_SECONDS)
    except EmailNotValidError as exc:
        raise InvalidEmail(str(exc)) from exc
    return result.normalized


async def validate_customer_email(value: object, *, check_deliverability: bool = True) -> str:
    """Syntax + domain deliverability (DNS, off the event loop). Returns the
    normalized address (domain lowercased). Never "fixes" a typo: anything
    that doesn't validate is rejected so the agent asks the customer again."""
    email = str(value or "").strip()
    if not email or len(email) > MAX_EMAIL_CHARS or _CONTROL.search(email) or any(c.isspace() for c in email):
        raise InvalidEmail("empty, too long, or contains spaces/control characters")
    return await asyncio.to_thread(_validate_email_sync, email, check_deliverability)


async def clean_ticket_input(
    *,
    customer_email: object,
    issue_description: object,
    summary_for_staff: object,
    customer_language: object,
    priority: object = "normal",
    customer_name: object = None,
    check_deliverability: bool = True,
) -> CleanTicketInput:
    """Raises InvalidEmail; every other field is normalized, never rejected."""
    email = await validate_customer_email(customer_email, check_deliverability=check_deliverability)
    name = clean_text(customer_name, MAX_NAME_CHARS) if customer_name else ""
    issue = clean_text(issue_description, MAX_ISSUE_CHARS)
    summary = clean_text(summary_for_staff, MAX_SUMMARY_CHARS) or issue[:MAX_SUMMARY_CHARS]
    return CleanTicketInput(
        customer_email=email,
        issue_description=issue or summary,
        summary_for_staff=summary,
        customer_language=normalize_language(customer_language),
        priority=normalize_priority(priority),
        customer_name=name or None,
    )
