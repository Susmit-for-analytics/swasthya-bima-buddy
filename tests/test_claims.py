"""Checks claim intimation: prepare, the spoken-yes guard, and saving.

No database and no model calls: db.insert_claim is replaced by a fake.

Run:
    pytest tests/test_claims.py -v
"""

import asyncio
import datetime as dt
import time
from types import SimpleNamespace

import pytest

from bima_buddy import callbacks
from bima_buddy.tools import claims
from bima_buddy.tools.claims import caller_said_yes, intimate_claim, prepare_claim, today_in_india

CARD = {
    "insurer": "Care Health Insurance Ltd",
    "plan_name": "Care Supreme",
    "policy_number": "SMP71234567",
    "member_name": "Ramesh Kumar Das",
    "tpa_helpline": "1800-000-1111",
    "sum_insured_rupees": 500_000,
}
YESTERDAY = (today_in_india() - dt.timedelta(days=1)).isoformat()


class _Ctx:
    """Just enough of ADK's ToolContext: state, session id, user id."""

    def __init__(self, card=CARD):
        self.state = {"ecard": dict(card)} if card else {}
        self.session = SimpleNamespace(id="session-1")
        self.user_id = "user-1"


def _tool(name):
    return SimpleNamespace(name=name)


def _prepared_ctx(seconds_ago=10.0):
    ctx = _Ctx()
    assert prepare_claim("City Hospital Kolkata", YESTERDAY, "dengue", ctx)["status"] == "success"
    ctx.state["pending_claim"]["prepared_at"] = time.time() - seconds_ago
    return ctx


# --- yes or no ----------------------------------------------------------------


@pytest.mark.parametrize(
    "words",
    ["haan, kar dijiye", "हाँ, कर दीजिए।", "হ্যাঁ, করুন", "Yes please", "ji haan", "theek hai"],
)
def test_clear_yes(words):
    assert caller_said_yes(words)


@pytest.mark.parametrize(
    "words",
    ["nahi", "नहीं, अभी मत करो", "না, পরে", "haan... nahi ruko", "wait", "umm", ""],
)
def test_not_a_clear_yes(words):
    assert not caller_said_yes(words)


# --- prepare_claim ---------------------------------------------------------------


def test_prepare_needs_the_ecard():
    result = prepare_claim("City Hospital", YESTERDAY, "dengue", _Ctx(card=None))
    assert result["status"] == "error"
    assert "paperclip" in result["ask_caller"]


def test_prepare_rejects_a_bad_date():
    assert prepare_claim("City Hospital", "kal", "dengue", _Ctx())["status"] == "error"
    long_ago = (today_in_india() - dt.timedelta(days=400)).isoformat()
    assert prepare_claim("City Hospital", long_ago, "dengue", _Ctx())["status"] == "error"


def test_prepare_returns_the_read_back_and_keeps_the_claim_pending():
    ctx = _Ctx()
    result = prepare_claim("City Hospital Kolkata", YESTERDAY, "dengue", ctx)
    assert result["status"] == "success"
    assert result["read_back"]["policy_number_ending_in"] == "4567"  # never the full number
    assert result["read_back"]["patient"] == "Ramesh Kumar Das"
    assert ctx.state["pending_claim"]["hospital"] == "City Hospital Kolkata"


def test_read_back_skips_separators_in_the_policy_number():
    ctx = _Ctx(card=CARD | {"policy_number": "4128/SMP/88231044/00/000"})
    result = prepare_claim("Apollo Gleneagles", YESTERDAY, "knee replacement", ctx)
    assert result["read_back"]["policy_number_ending_in"] == "0000"


# --- the spoken-yes guard (before_tool_callback) -------------------------------------


def test_guard_ignores_read_only_tools():
    assert callbacks.require_spoken_yes(_tool("estimate_out_of_pocket"), {}, _Ctx()) is None


def test_guard_blocks_without_a_prepared_claim():
    result = callbacks.require_spoken_yes(_tool("intimate_claim"), {"caller_confirmation": "haan"}, _Ctx())
    assert "Blocked" in result["error_message"]


def test_guard_blocks_prepare_and_save_in_one_breath():
    ctx = _prepared_ctx(seconds_ago=0.1)
    result = callbacks.require_spoken_yes(_tool("intimate_claim"), {"caller_confirmation": "haan"}, ctx)
    assert "Blocked" in result["error_message"]


def test_guard_blocks_a_no():
    ctx = _prepared_ctx()
    result = callbacks.require_spoken_yes(_tool("intimate_claim"), {"caller_confirmation": "nahi, ruko"}, ctx)
    assert "Blocked" in result["error_message"]


def test_guard_lets_a_clear_yes_through():
    ctx = _prepared_ctx()
    assert callbacks.require_spoken_yes(_tool("intimate_claim"), {"caller_confirmation": "হ্যাঁ, করুন"}, ctx) is None


# --- intimate_claim ----------------------------------------------------------------


def test_intimate_saves_exactly_what_was_read_back(monkeypatch):
    saved = []

    async def fake_insert(claim):
        saved.append(claim)
        return "CLM-1001", True

    monkeypatch.setattr(claims.db, "insert_claim", fake_insert)
    ctx = _prepared_ctx()
    result = asyncio.run(intimate_claim("haan, kar dijiye", ctx))

    assert result == result | {"status": "success", "claim_ref": "CLM-1001", "already_registered": False}
    assert saved[0]["policy_number"] == "SMP71234567"
    assert saved[0]["hospital"] == "City Hospital Kolkata"
    assert saved[0]["caller_said"] == "haan, kar dijiye"
    assert ctx.state["pending_claim"] is None
    assert ctx.state["claims"][0]["claim_ref"] == "CLM-1001"


def test_same_claim_twice_gets_the_same_key(monkeypatch):
    keys = []

    async def fake_insert(claim):
        keys.append(claim["idempotency_key"])
        return "CLM-1001", len(keys) == 1

    monkeypatch.setattr(claims.db, "insert_claim", fake_insert)
    ctx = _prepared_ctx()
    pending = dict(ctx.state["pending_claim"])
    asyncio.run(intimate_claim("haan", ctx))
    ctx.state["pending_claim"] = pending  # the model retries the same claim
    second = asyncio.run(intimate_claim("haan", ctx))

    assert keys[0] == keys[1]
    assert second["already_registered"] is True
    assert len(ctx.state["claims"]) == 1


def test_database_down_gives_the_helpline(monkeypatch):
    async def broken_insert(claim):
        raise ConnectionError("Cloud SQL unreachable")

    monkeypatch.setattr(claims.db, "insert_claim", broken_insert)
    ctx = _prepared_ctx()
    result = asyncio.run(intimate_claim("haan", ctx))
    assert result["status"] == "error"
    assert "1800-000-1111" in result["ask_caller"]
    assert ctx.state["pending_claim"]  # kept, so it can be tried again


def test_voice_agent_has_the_claim_tools_and_the_guard():
    from bima_buddy.agent import root_agent

    names = {getattr(t, "__name__", getattr(t, "name", None)) for t in root_agent.tools}
    assert {"prepare_claim", "intimate_claim"} <= names
    assert root_agent.before_tool_callback is callbacks.require_spoken_yes
