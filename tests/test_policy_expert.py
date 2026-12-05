"""Checks how the Policy Expert is wired. No model or search calls.

Run:
    pytest tests/test_policy_expert.py -v
"""

from google.adk.tools import AgentTool, VertexAiSearchTool

from bima_buddy import config
from bima_buddy.agent import root_agent
from bima_buddy.policy_expert import policy_expert


def test_policy_expert_has_only_the_search_tool():
    # VertexAiSearchTool cannot share an agent with other tools.
    assert len(policy_expert.tools) == 1
    assert isinstance(policy_expert.tools[0], VertexAiSearchTool)


def test_policy_expert_searches_the_policy_datastore():
    tool = policy_expert.tools[0]
    assert tool.data_store_id == config.get_settings().policy_datastore
    assert tool.data_store_id.endswith(
        "/locations/global/collections/default_collection/dataStores/"
        + config.POLICY_DATASTORE_ID
    )


def test_policy_expert_uses_reasoning_model():
    assert policy_expert.model.model == config.get_settings().reasoning_model


def test_voice_agent_calls_policy_expert_as_a_tool():
    agent_tools = [t for t in root_agent.tools if isinstance(t, AgentTool)]
    assert [t.agent.name for t in agent_tools] == ["policy_expert"]
    # A Live agent cannot transfer to a text agent, so no sub_agents.
    assert root_agent.sub_agents == []


def test_policy_expert_replies_in_the_callers_language():
    from bima_buddy.prompts import POLICY_EXPERT_INSTRUCTION, VOICE_INSTRUCTION

    for language in ("Hindi", "Bengali", "English", "Hinglish"):
        assert language in POLICY_EXPERT_INSTRUCTION
    # The voice agent tells the Policy Expert which language to reply in.
    assert "Reply in" in VOICE_INSTRUCTION
