"""Checks the ADK eval setup (evals/voice_twin) without calling a model.

Run: pytest tests/test_evals.py -v
"""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
EVALS = ROOT / "evals" / "voice_twin"
sys.path.insert(0, str(ROOT / "evals"))

from voice_twin import agent as twin  # noqa: E402

from bima_buddy.agent import root_agent as voice_agent  # noqa: E402
from bima_buddy.callbacks import WRITE_TOOLS, require_spoken_yes  # noqa: E402


def _names(tools):
    return [getattr(t, "name", getattr(t, "__name__", None)) for t in tools]


def test_twin_has_the_voice_agents_tools_and_callbacks():
    assert _names(twin.root_agent.tools) == _names(voice_agent.tools)
    assert twin.root_agent.name == voice_agent.name
    # The spoken-yes gate runs before the mock, so it is tested too.
    assert twin.root_agent.before_tool_callback == [require_spoken_yes, twin.sandbox_writes]
    assert twin.root_agent.after_tool_callback is voice_agent.after_tool_callback


def test_every_write_tool_is_mocked():
    for name in [*WRITE_TOOLS, "request_human_callback", "check_case_status"]:
        result = twin.sandbox_writes(SimpleNamespace(name=name), {}, None)
        assert result["status"] == "success"
    assert twin.sandbox_writes(SimpleNamespace(name="estimate_out_of_pocket"), {}, None) is None
    assert twin.sandbox_writes(SimpleNamespace(name="policy_expert"), {}, None) is None


def test_twin_is_told_about_the_card_in_state():
    card = {"insurer": "Care Health Insurance Ltd", "plan_name": "Care Supreme", "policy_number": "SMP71234567",
            "member_name": "Ramesh Kumar Das", "sum_insured": "5,00,000"}
    text = twin.twin_instruction(SimpleNamespace(state={"ecard": card}))
    assert "SMP71234567" in text and "typed, not spoken" in text
    assert "e-card in the chat" not in twin.twin_instruction(SimpleNamespace(state={}))


def test_eval_files_are_valid():
    from google.adk.evaluation.eval_config import EvalConfig
    from google.adk.evaluation.eval_set import EvalSet

    config = EvalConfig.model_validate_json((EVALS / "test_config.json").read_text(encoding="utf-8"))
    assert set(config.criteria) == {
        "tool_trajectory_avg_score", "rubric_based_final_response_quality_v1",
        "rubric_based_tool_use_quality_v1", "hallucinations_v1",
    }
    cases = EvalSet.model_validate_json((EVALS / "voice_cases.test.json").read_text(encoding="utf-8")).eval_cases
    assert len(cases) == 10
    tools = set(_names(voice_agent.tools))
    for case in cases:
        for turn in case.conversation:
            assert {t.name for t in turn.intermediate_data.tool_uses} <= tools
            assert turn.rubrics, case.eval_id  # every turn has its own check


@pytest.mark.parametrize("word", ["हमें", "আমার", "Papa", "My father"])
def test_cases_cover_the_four_ways_families_speak(word):
    assert word in (EVALS / "voice_cases.test.json").read_text(encoding="utf-8")
