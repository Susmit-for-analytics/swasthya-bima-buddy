"""Checks the hand-off to a human: triggers, priority, phone check, fallback.

No database and no model calls: db.insert_handoff is replaced by a fake.

Run:
    pytest tests/test_handoff.py -v
"""

import asyncio
from types import SimpleNamespace

import pytest

from bima_buddy import callbacks
from bima_buddy.db import HANDOFF_MOVES
from bima_buddy.tools import handoff
from bima_buddy.tools.handoff import PRIORITY, normalise_phone, request_human_callback

CARD = {
    "insurer": "Care Health Insurance Ltd",
    "plan_name": "Care Supreme",
    "policy_number": "SMP71234567",
    "member_name": "Ramesh Kumar Das",
    "tpa_helpline": "1800-000-1111",
}
BLURRY = {"status": "error", "error_message": "Photo too blurry to read (sharpness 5).", "ask_caller": "retake"}
NO_PHOTO = {"status": "error", "error_message": "No e-card photo has been attached in this session."}
BLOCKED = {"status": "error", "error_message": "Blocked: the caller has not clearly said yes."}
OK = {"status": "success"}


class _Ctx:
    """Just enough of ADK's ToolContext / CallbackContext."""

    def __init__(self, card=CARD):
        self.state = {"ecard": dict(card)} if card else {}
        self.session = SimpleNamespace(id="session-1")
        self.user_id = "user-1"


def _after(tool_name, response, ctx):
    return callbacks.watch_for_handoff(SimpleNamespace(name=tool_name), {}, ctx, response)


# --- triggers (watch_for_handoff) ------------------------------------------------------


def test_trigger_unclear_ecard_after_two_failed_photos():
    ctx = _Ctx()
    assert _after("read_ecard", BLURRY, ctx) is None
    result = _after("read_ecard", BLURRY, ctx)
    assert result["handoff_suggested"] == "unclear_ecard"
    assert result["ask_caller"] == "retake"  # the original result is kept


def test_trigger_unclear_ecard_counts_photos_refused_in_the_chat():
    ctx = _Ctx()
    ctx.state["ecard_failures"] = 2  # set by handle_chat_upload
    assert _after("read_ecard", NO_PHOTO, ctx)["handoff_suggested"] == "unclear_ecard"


def test_trigger_tool_errors_after_three_in_a_row():
    ctx = _Ctx()
    error = {"status": "error", "error_message": "Missing: hospital_name."}
    assert _after("prepare_claim", error, ctx) is None
    assert _after("estimate_out_of_pocket", error, ctx) is None
    assert _after("prepare_claim", error, ctx)["handoff_suggested"] == "tool_errors"


def test_a_success_resets_the_error_count():
    ctx = _Ctx()
    error = {"status": "error", "error_message": "Missing: hospital_name."}
    _after("prepare_claim", error, ctx)
    _after("prepare_claim", error, ctx)
    _after("estimate_out_of_pocket", OK, ctx)
    assert _after("prepare_claim", error, ctx) is None


def test_blocked_by_the_spoken_yes_guard_is_not_an_error():
    ctx = _Ctx()
    for _ in range(4):
        assert _after("intimate_claim", BLOCKED, ctx) is None


def test_trigger_denial_risk_when_not_covered():
    answer = "Cosmetic surgery is excluded.\nSource: Care Health, Care Supreme Policy Wording, Exclusions\nCoverage: not covered"
    result = _after("policy_expert", answer, _Ctx())
    assert result["handoff_suggested"] == "denial_risk"
    assert result["result"] == answer


def test_trigger_not_in_wording_when_there_is_no_source():
    result = _after("policy_expert", "मेरे पास जो policy wording है, उसमें यह नहीं लिखा है।", _Ctx())
    assert result["handoff_suggested"] == "not_in_wording"


def test_a_normal_policy_answer_triggers_nothing():
    answer = "Pre-existing diseases are covered after 36 months.\nSource: Care Health, Care Supreme, clause 4.1"
    assert _after("policy_expert", answer, _Ctx()) is None


# --- priority and phone ------------------------------------------------------------------


def test_priority_is_decided_in_code():
    assert PRIORITY["distress"] == "urgent"
    assert PRIORITY["asked_for_human"] == "high"
    assert PRIORITY["denial_risk"] == "high"
    assert PRIORITY["not_in_wording"] == PRIORITY["unclear_ecard"] == PRIORITY["tool_errors"] == "normal"


@pytest.mark.parametrize(
    "spoken, digits",
    [
        ("98300 12345", "9830012345"),
        ("+91 98300-12345", "9830012345"),
        ("098300 12345", "9830012345"),
        ("12345 67890", None),  # Indian mobiles start with 6 to 9
        ("98300 1234", None),   # 9 digits
    ],
)
def test_normalise_phone(spoken, digits):
    assert normalise_phone(spoken) == digits


# --- request_human_callback ----------------------------------------------------------------


def _fake_db(monkeypatch, saved):
    async def fake_insert(h):
        saved.append(h)
        return "HO-501", len(saved) == 1

    monkeypatch.setattr(handoff.db, "insert_handoff", fake_insert)


def test_distress_is_saved_urgent_with_the_session_context(monkeypatch):
    saved = []
    _fake_db(monkeypatch, saved)
    ctx = _Ctx()
    ctx.state["claims"] = [{"claim_ref": "CLM-1001"}]
    result = asyncio.run(request_human_callback(
        "distress", "Son of Ramesh Kumar Das, in ICU, very worried about the bill.", "Hindi", ctx, "+91 98300 12345"
    ))
    assert result["status"] == "success" and result["ticket"] == "HO-501"
    assert saved[0]["priority"] == "urgent"
    assert saved[0]["callback_phone"] == "9830012345"
    assert saved[0]["context"]["ecard"]["policy_number"] == "SMP71234567"
    assert saved[0]["context"]["claims"] == ["CLM-1001"]
    assert result["phone_read_back"] == "9 8 3 0 0 1 2 3 4 5"  # Buddy reads it back after booking


def test_unknown_reason_becomes_other(monkeypatch):
    saved = []
    _fake_db(monkeypatch, saved)
    asyncio.run(request_human_callback("billing_dispute", "Bill question.", "English", _Ctx()))
    assert saved[0]["reason"] == "other"


def test_bad_phone_is_asked_again(monkeypatch):
    saved = []
    _fake_db(monkeypatch, saved)
    result = asyncio.run(request_human_callback("asked_for_human", "Wants a person.", "Bengali", _Ctx(), "12345"))
    assert result["status"] == "error"
    assert "digit by digit" in result["ask_caller"]
    assert saved == []


def test_asking_twice_gives_the_same_ticket(monkeypatch):
    saved = []
    _fake_db(monkeypatch, saved)
    ctx = _Ctx()
    asyncio.run(request_human_callback("asked_for_human", "Wants a person.", "Hindi", ctx))
    second = asyncio.run(request_human_callback("asked_for_human", "Wants a person.", "Hindi", ctx))
    assert second["already_requested"] is True
    assert len(ctx.state["handoffs"]) == 1


def test_database_down_gives_the_helpline(monkeypatch):
    async def broken(h):
        raise ConnectionError("Cloud SQL unreachable")

    monkeypatch.setattr(handoff.db, "insert_handoff", broken)
    result = asyncio.run(request_human_callback("distress", "ICU, panicking.", "Hindi", _Ctx()))
    assert result["status"] == "error"
    assert "1800-000-1111" in result["ask_caller"]

    no_card = asyncio.run(request_human_callback("distress", "ICU, panicking.", "Hindi", _Ctx(card=None)))
    assert "insurance desk" in no_card["ask_caller"]


# --- lifecycle and wiring -------------------------------------------------------------------


def test_handoff_lifecycle_moves():
    assert HANDOFF_MOVES["open"] == {"assigned", "closed"}
    assert HANDOFF_MOVES["assigned"] == {"called_back", "closed"}
    assert HANDOFF_MOVES["called_back"] == {"closed"}
    assert HANDOFF_MOVES["closed"] == set()  # a closed ticket never reopens


def test_handoff_is_not_gated_by_the_spoken_yes_guard():
    # A family in distress must never be asked to confirm twice.
    assert "request_human_callback" not in callbacks.WRITE_TOOLS


def test_voice_agent_has_the_handoff_tool_and_watcher():
    from bima_buddy.agent import root_agent

    names = {getattr(t, "__name__", getattr(t, "name", None)) for t in root_agent.tools}
    assert "request_human_callback" in names
    assert root_agent.after_tool_callback is callbacks.watch_for_handoff


def test_a_repeated_policy_question_does_not_start_a_second_lookup():
    from bima_buddy.callbacks import require_spoken_yes, watch_for_handoff

    ctx = _Ctx()
    tool = type("T", (), {"name": "policy_expert"})()
    assert require_spoken_yes(tool, {"request": "q"}, ctx) is None  # first lookup runs
    second = require_spoken_yes(tool, {"request": "q again"}, ctx)
    assert second["status"] == "pending" and "Still checking" in second["message"]
    # the repeat's reply is not mistaken for "not in the wording", and keeps the lookup marked
    assert watch_for_handoff(tool, {}, ctx, second) is None
    assert ctx.state["policy_expert_started_at"]
    # the real answer arrives: the lookup is done, the next question may run
    watch_for_handoff(tool, {}, ctx, "Room rent: no limit. Source: Care Supreme, clause 3.1")
    assert ctx.state["policy_expert_started_at"] is None
    assert require_spoken_yes(tool, {"request": "next"}, ctx) is None
