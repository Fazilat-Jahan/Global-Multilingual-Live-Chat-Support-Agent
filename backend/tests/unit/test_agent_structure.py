"""Static checks of the agent graph (no LLM calls): native handoffs only,
the one shared model object, and the verbatim multilingual rule in every
customer-facing agent (CLAUDE.md §5 rules 1-3, spec §7, §7.4)."""

from backend.agents.escalation import escalation_agent
from backend.agents.rag import rag_agent
from backend.agents.triage import triage_agent
from backend.model_provider import chat_model

MULTILINGUAL_RULE = (
    "Always respond in the same language the user wrote in, unless the user explicitly requests another language."
)
CUSTOMER_FACING_AGENTS = (triage_agent, rag_agent, escalation_agent)


def _normalized(text: str) -> str:
    return " ".join(text.split())


def test_triage_hands_off_to_rag_and_escalation_only() -> None:
    assert triage_agent.handoffs == [rag_agent, escalation_agent]


def test_rag_hands_off_to_escalation_only() -> None:
    assert rag_agent.handoffs == [escalation_agent]


def test_escalation_has_no_handoffs() -> None:
    assert escalation_agent.handoffs == []


def test_every_agent_uses_the_shared_chat_model() -> None:
    for agent in CUSTOMER_FACING_AGENTS:
        assert agent.model is chat_model, agent.name


def test_multilingual_rule_is_verbatim_in_every_customer_facing_agent() -> None:
    for agent in CUSTOMER_FACING_AGENTS:
        assert isinstance(agent.instructions, str)
        assert MULTILINGUAL_RULE in _normalized(agent.instructions), agent.name


def test_agents_expose_only_their_spec_tools() -> None:
    """Spec §7.5: order lookup/refund tools are gone; the only tools are KB
    search (RAG) and ticket creation/notification (Escalation)."""
    assert [tool.name for tool in triage_agent.tools] == []
    assert [tool.name for tool in rag_agent.tools] == ["search_knowledge_base"]
    assert {tool.name for tool in escalation_agent.tools} == {"create_support_ticket", "notify_human_team"}
