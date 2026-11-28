"""Ties persistence (Postgres via backend.db), the fast session cache
(Redis via backend.services.session_service), and the guardrail-wrapped
agent runner together into one entrypoint: handle_message(). This is what
Phase 6's WebSocket handler calls per incoming customer message.

Session restoration: given only a session_id, load_or_create reloads the
conversation's prior messages from Postgres and resumes with whichever
agent last responded — so a reconnect continues the same conversation
coherently instead of starting over.
"""

import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

from agents import Agent

from backend.agents.escalation import escalation_agent
from backend.agents.rag import rag_agent
from backend.agents.triage import triage_agent
from backend.db import repository
from backend.db.connection import AsyncSessionLocal
from backend.db.models import Conversation, ConversationStatus
from backend.guardrails.context import SupportContext
from backend.guardrails.runner import StreamEvent, TurnOutcome, run_turn, stream_turn
from backend.guardrails.security import detect_language, mask_emails
from backend.llm.fallback_model import current_turn_llm
from backend.services import session_service

logger = logging.getLogger(__name__)

# Spec 9.1 input limits enforced on the conversation (the per-message and
# per-frame limits live in the WebSocket handler).
MAX_MESSAGES_PER_CONVERSATION = 200
MAX_HISTORY_MESSAGES = 50
CONVERSATION_LIMIT_MESSAGE = (
    "This conversation has reached its message limit. Please start a new conversation to keep chatting."
)


class ConversationLimitReached(Exception):
    """Spec 9.1: the conversation already holds MAX_MESSAGES_PER_CONVERSATION
    messages; it has been closed and the message was not stored."""


_AGENT_REGISTRY: dict[str, Agent] = {
    triage_agent.name: triage_agent,
    rag_agent.name: rag_agent,
    escalation_agent.name: escalation_agent,
}


@dataclass
class ConversationSession:
    conversation: Conversation
    resume_agent: Agent
    input_history: list[dict]


async def load_or_create(
    session_id: str, customer_id: str | None = None, current_user_message_id: str | None = None
) -> ConversationSession:
    """Load (or start) the session's conversation and the agent input history.

    When current_user_message_id is given, that user message is already
    persisted (spec 12.1) and is excluded from the history — the runner
    appends it as the current turn — together with any user messages
    persisted after it (still queued, not yet this turn's business).
    """
    # Fast path: Redis holds session_id -> conversation_id, so a warm cache
    # skips straight to a primary-key lookup. Postgres (queried by the
    # indexed session_id) is always the fallback and the source of truth —
    # a cache miss, a stale/evicted entry, or Redis being down all just fall
    # through to it, never silently lose data.
    cached_conversation_id = await session_service.get_cached_conversation_id(session_id)

    logger.info("Postgres session open starting (session=%s)", session_id)
    async with AsyncSessionLocal() as db:
        logger.info("Postgres session open completed (session=%s)", session_id)
        conversation = None
        if cached_conversation_id:
            logger.info("Postgres get_conversation_by_id starting (session=%s)", session_id)
            conversation = await repository.get_conversation_by_id(db, uuid.UUID(cached_conversation_id))
            logger.info(
                "Postgres get_conversation_by_id completed (session=%s, found=%s)",
                session_id,
                conversation is not None,
            )
        if conversation is None:
            logger.info("Postgres get_or_create_conversation starting (session=%s)", session_id)
            conversation = await repository.get_or_create_conversation(db, session_id, customer_id)
            logger.info("Postgres get_or_create_conversation completed (session=%s)", session_id)
        logger.info("Postgres get_messages starting (session=%s)", session_id)
        messages = await repository.get_messages(db, conversation.id)
        logger.info("Postgres get_messages completed (session=%s, count=%d)", session_id, len(messages))

    input_history = _build_input_history(messages, current_user_message_id)

    last_assistant_message = next((m for m in reversed(messages) if m.role == "assistant" and m.agent), None)
    resume_agent = (
        _AGENT_REGISTRY.get(last_assistant_message.agent, triage_agent) if last_assistant_message else triage_agent
    )

    await session_service.cache_conversation_id(session_id, str(conversation.id))
    logger.info(
        "Conversation %s loaded for session %s (resume_agent=%s, history_length=%d)",
        conversation.id,
        session_id,
        resume_agent.name,
        len(input_history),
    )
    return ConversationSession(conversation=conversation, resume_agent=resume_agent, input_history=input_history)


def _build_input_history(messages: list, current_user_message_id: str | None) -> list[dict]:
    current = next((m for m in messages if str(m.id) == current_user_message_id), None)
    history: list[dict] = []
    for m in messages:
        if m.role not in ("user", "assistant"):
            continue
        if current is not None and m.role == "user" and (m is current or m.created_at > current.created_at):
            continue
        history.append({"role": m.role, "content": m.content})
    # Spec 9.1: only the 50 most recent messages are sent to the LLM (FIFO).
    return history[-MAX_HISTORY_MESSAGES:]


async def _get_conversation_id(session_id: str, customer_id: str | None) -> uuid.UUID:
    cached_conversation_id = await session_service.get_cached_conversation_id(session_id)
    async with AsyncSessionLocal() as db:
        conversation = None
        if cached_conversation_id:
            conversation = await repository.get_conversation_by_id(db, uuid.UUID(cached_conversation_id))
        if conversation is None:
            conversation = await repository.get_or_create_conversation(db, session_id, customer_id)
    await session_service.cache_conversation_id(session_id, str(conversation.id))
    return conversation.id


async def persist_user_message(session_id: str, user_message: str, customer_id: str | None = None) -> str:
    """Spec 12.1: commit the user's message before message_received is sent.
    Returns the persisted Message id. Emails are masked (rule 13).

    Raises ConversationLimitReached (after closing the conversation) when it
    already holds MAX_MESSAGES_PER_CONVERSATION messages (spec 9.1).
    """
    conversation_id = await _get_conversation_id(session_id, customer_id)
    async with AsyncSessionLocal() as db:
        if await repository.count_messages(db, conversation_id) >= MAX_MESSAGES_PER_CONVERSATION:
            await repository.update_conversation(db, conversation_id, status=ConversationStatus.CLOSED)
            logger.info("Conversation %s reached the message limit; closed", conversation_id)
            raise ConversationLimitReached
        logger.info("Postgres add_message (user) starting (conversation=%s)", conversation_id)
        message = await repository.add_message(db, conversation_id, role="user", content=mask_emails(user_message))
        logger.info("Postgres add_message (user) completed (conversation=%s)", conversation_id)
    return str(message.id)


async def _build_support_context(
    session_id: str, customer_id: str | None, conversation_id: str, client_ip: str | None = None
) -> SupportContext:
    """SupportContext for a new turn (never sent to the LLM)."""
    logger.info("Support context built for session %s", session_id)
    return SupportContext(
        session_id=session_id,
        customer_id=customer_id,
        conversation_id=conversation_id,
        client_ip=client_ip,
    )


def _assistant_metadata(outcome: TurnOutcome) -> dict:
    metadata: dict = {"blocked": outcome.blocked, "block_reason": outcome.block_reason}
    # Spec 6.1.1: which provider/model produced this reply (set by
    # FallbackChatModel on the turn's holder; absent if no model answered).
    usage = current_turn_llm.get()
    if usage is not None and usage.provider:
        metadata["llm_provider"] = usage.provider
        metadata["llm_model"] = usage.model
    return metadata


async def record_assistant_reply(conversation: Conversation, user_message: str, outcome: TurnOutcome) -> str:
    """Commit the assistant's reply (and conversation status) — spec 12.1:
    this happens before response_completed / a terminal error is sent.
    Returns the persisted assistant Message id."""
    logger.info("record_assistant_reply starting (conversation=%s)", conversation.id)
    async with AsyncSessionLocal() as db:
        logger.info("Postgres add_message (assistant) starting (conversation=%s)", conversation.id)
        message = await repository.add_message(
            db,
            conversation.id,
            role="assistant",
            # Spec 16 / CLAUDE.md §5 rule 13: customer emails never live in
            # messages.content (only on the ticket).
            content=mask_emails(outcome.output_text),
            agent=outcome.final_agent.name,
            metadata=_assistant_metadata(outcome),
        )
        logger.info("Postgres add_message (assistant) completed (conversation=%s)", conversation.id)
        message_id = str(message.id)

        if outcome.blocked:
            logger.info("record_assistant_reply completed early (blocked, conversation=%s)", conversation.id)
            return message_id

        detected_language = detect_language(user_message)
        if outcome.final_agent.name == escalation_agent.name:
            await repository.mark_escalated(db, conversation.id)
            if detected_language:
                await repository.update_conversation(db, conversation.id, detected_language=detected_language)
        else:
            await repository.update_conversation(
                db,
                conversation.id,
                status=ConversationStatus.WAITING_FOR_USER,
                detected_language=detected_language,
            )
    logger.info("record_assistant_reply completed (conversation=%s)", conversation.id)
    return message_id


async def record_turn(conversation: Conversation, user_message: str, outcome: TurnOutcome) -> str:
    """Persist both sides of a turn, user first. Returns the assistant
    Message id. Used when the user message was not persisted on receipt."""
    async with AsyncSessionLocal() as db:
        await repository.add_message(db, conversation.id, role="user", content=mask_emails(user_message))
    return await record_assistant_reply(conversation, user_message, outcome)


async def persist_error_reply(session_id: str, text: str) -> str | None:
    """Best effort: persist a terminal error reply before the error event is
    sent (spec 12.1 error path). Returns the Message id, or None if even this
    write failed (e.g. Postgres is the thing that is down)."""
    try:
        conversation_id = await _get_conversation_id(session_id, None)
        async with AsyncSessionLocal() as db:
            message = await repository.add_message(
                db,
                conversation_id,
                role="assistant",
                content=text,
                metadata={"blocked": True, "block_reason": "internal_error"},
            )
        return str(message.id)
    except Exception:
        logger.exception("Could not persist error reply for session %s", session_id)
        return None


async def handle_message(
    session_id: str, user_message: str, customer_id: str | None = None
) -> tuple[TurnOutcome, Conversation]:
    """Non-streaming entrypoint: persists the user message, runs one
    guardrail-wrapped agent turn, then persists the assistant reply."""
    user_message_id = await persist_user_message(session_id, user_message, customer_id)
    session = await load_or_create(session_id, customer_id, current_user_message_id=user_message_id)
    support_context = await _build_support_context(session_id, customer_id, str(session.conversation.id))

    outcome = await run_turn(session.resume_agent, user_message, support_context, history=session.input_history)
    await record_assistant_reply(session.conversation, user_message, outcome)
    return outcome, session.conversation


# Events that announce the end of a turn: held back until the assistant
# reply is committed, then sent carrying its message_id (spec 12, 12.1).
_TERMINAL_EVENT_KINDS = ("response_completed", "escalation")


async def stream_message(
    session_id: str,
    user_message: str,
    customer_id: str | None = None,
    user_message_id: str | None = None,
    client_ip: str | None = None,
) -> AsyncIterator[StreamEvent]:
    """Streaming counterpart to handle_message() — what the WebSocket
    handler uses. Yields protocol-shaped StreamEvents as the turn runs.

    Spec 12.1 ordering: the user message is persisted before the turn (by
    the caller on receipt, passing user_message_id, or here if None); the
    assistant reply is committed before response_completed / escalation are
    yielded, and both carry the persisted assistant message_id. The final
    "outcome" event is an internal sentinel the handler must not forward.
    """
    if user_message_id is None:
        user_message_id = await persist_user_message(session_id, user_message, customer_id)
    session = await load_or_create(session_id, customer_id, current_user_message_id=user_message_id)
    support_context = await _build_support_context(
        session_id, customer_id, str(session.conversation.id), client_ip=client_ip
    )

    logger.info("Handing off to agent runner for session %s (agent=%s)", session_id, session.resume_agent.name)
    outcome: TurnOutcome | None = None
    held_back: list[StreamEvent] = []
    event_count = 0
    async for event in stream_turn(session.resume_agent, user_message, support_context, history=session.input_history):
        event_count += 1
        logger.info("Agent runner event #%d for session %s: kind=%s", event_count, session_id, event.kind)
        if event.kind == "outcome":
            outcome = event.payload["outcome"]
            continue
        if event.kind in _TERMINAL_EVENT_KINDS:
            held_back.append(event)
            continue
        yield event
    logger.info("Agent runner finished for session %s (%d events total)", session_id, event_count)

    if outcome is None:
        return

    logger.info(
        "Persisting assistant reply for session %s (final_agent=%s, blocked=%s)",
        session_id,
        outcome.final_agent.name,
        outcome.blocked,
    )
    message_id = await record_assistant_reply(session.conversation, user_message, outcome)
    for event in held_back:
        yield StreamEvent(event.kind, {**event.payload, "message_id": message_id})
    yield StreamEvent("outcome", {"outcome": outcome})
