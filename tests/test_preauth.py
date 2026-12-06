"""Checks the cashless pre-auth draft: prepare, the spoken-yes guard, saving,
the family's status, and the desk's review. No database and no model calls.

Run:
    pytest tests/test_preauth.py -v
"""

import asyncio
import datetime as dt
import time
from types import SimpleNamespace

from bima_buddy import callbacks
from bima_buddy.tools import preauth
from bima_buddy.tools.claims import today_in_india
from bima_buddy.tools.preauth import prepare_preauth, preauth_status, save_preauth_draft
from claims_desk import tools as desk

CARD = {
    "insurer": "Care Health Insurance Ltd",
    "plan_name": "Care Supreme",
    "policy_number": "SMP71234567",
    "member_name": "Ramesh Kumar Das",
    "sum_insured_rupees": 500_000,
}
YESTERDAY = (today_in_india() - dt.timedelta(days=1)).isoformat()
UTC = dt.timezone.utc


class _Ctx:
    """Just enough of ADK's ToolContext: state, session id, user id."""

    def __init__(self, card=CARD, claims=None):
        self.state = {"ecard": dict(card)} if card else {}
        if claims:
            self.state["claims"] = claims
        self.session = SimpleNamespace(id="session-1")
        self.user_id = "user-1"


def _prepare(ctx, **changes):
    args = dict(diagnosis="dengue", planned_treatment="medical management", room_rent_per_day=6000,
                expected_days=4, hospital_estimate=150_000, hospital_name="City Hospital Kolkata",
                admission_date=YESTERDAY, room_type="single private") | changes
    return prepare_preauth(tool_context=ctx, **args)


def _prepared_ctx(seconds_ago=10.0):
    ctx = _Ctx()
    assert _prepare(ctx)["status"] == "success"
    ctx.state["pending_preauth"]["prepared_at"] = time.time() - seconds_ago
    return ctx


# --- prepare_preauth ---------------------------------------------------------------


def test_prepare_needs_the_ecard():
    result = _prepare(_Ctx(card=None))
    assert result["status"] == "error" and "e-card" in result["ask_caller"]


def test_prepare_asks_for_what_is_missing():
    result = _prepare(_Ctx(), diagnosis="", hospital_estimate=0)
    assert result["status"] == "error"
    assert "diagnosis" in result["error_message"] and "hospital_estimate" in result["error_message"]


def test_prepare_refuses_an_estimate_below_the_room_rent():
    result = _prepare(_Ctx(), hospital_estimate=10_000)  # 4 days x 6,000 alone is 24,000
    assert result["status"] == "error"


def test_prepare_reuses_the_claim_raised_on_the_call():
    ctx = _Ctx(claims=[{"claim_ref": "CLM-1001", "hospital": "AMRI Dhakuria", "admission_date": YESTERDAY}])
    result = _prepare(ctx, hospital_name="", admission_date="")
    assert result["status"] == "success"
    assert result["read_back"]["hospital"] == "AMRI Dhakuria"
    assert ctx.state["pending_preauth"]["claim_ref"] == "CLM-1001"


def test_prepare_works_out_the_family_share_with_the_estimator():
    # SI 5L, room limit 1% = 5,000/day, room 6,000 x 4, rest of the estimate 1,26,000:
    # room excess 4,000 + proportionate deduction 21,000 -> family pays 25,000.
    ctx = _Ctx()
    result = _prepare(ctx)
    pending = ctx.state["pending_preauth"]
    assert pending["family_share_estimate"] == 25_000
    assert pending["estimate"]["eligible_room_rent_per_day"] == 5_000
    assert result["read_back"]["family_share_estimate"] == "₹25,000 (estimate only)"
    assert result["read_back"]["hospital_estimate"] == "₹1,50,000"  # Indian grouping, as said aloud
    assert result["read_back"]["policy_number_ending_in"] == "4567"


def test_no_room_rent_limit_means_no_deduction():
    # Seen on Cloud Run: the Policy Expert said Care Supreme has no room-rent
    # limit, but the draft used the default 1% and showed a ₹25,000 share.
    ctx = _Ctx()
    result = _prepare(ctx, room_rent_limit_pct_of_si=0)
    assert ctx.state["pending_preauth"]["family_share_estimate"] == 0
    assert result["read_back"]["room_rent_limit_used"] == "no room-rent limit"


def test_an_unknown_limit_is_said_to_be_assumed():
    result = _prepare(_Ctx())  # limit left out
    assert result["read_back"]["room_rent_limit_used"] == (
        "1% of sum insured (₹5,000 per day), assumed: not checked in the policy wording")


# --- the spoken-yes guard ------------------------------------------------------------


def test_guard_blocks_without_a_prepared_draft():
    result = callbacks.require_spoken_yes(SimpleNamespace(name="save_preauth_draft"),
                                          {"caller_confirmation": "haan"}, _Ctx())
    assert "prepare_preauth" in result["error_message"]


def test_guard_blocks_prepare_and_save_in_one_breath():
    result = callbacks.require_spoken_yes(SimpleNamespace(name="save_preauth_draft"),
                                          {"caller_confirmation": "haan"}, _prepared_ctx(seconds_ago=0.1))
    assert "Blocked" in result["error_message"]


def test_guard_asks_the_pre_auth_question_again_after_a_no():
    result = callbacks.require_spoken_yes(SimpleNamespace(name="save_preauth_draft"),
                                          {"caller_confirmation": "না, পরে"}, _prepared_ctx())
    assert "cashless request" in result["error_message"]


def test_guard_lets_a_clear_yes_through():
    assert callbacks.require_spoken_yes(SimpleNamespace(name="save_preauth_draft"),
                                        {"caller_confirmation": "हाँ, भेज दीजिए"}, _prepared_ctx()) is None


# --- save_preauth_draft and preauth_status -----------------------------------------


def test_save_keeps_exactly_what_was_read_back_and_retries_get_the_same_key(monkeypatch):
    saved = []

    async def fake_insert(draft):
        saved.append(draft)
        return "PA-2001", len(saved) == 1

    monkeypatch.setattr(preauth.db, "insert_preauth", fake_insert)
    ctx = _prepared_ctx()
    pending = dict(ctx.state["pending_preauth"])
    first = asyncio.run(save_preauth_draft("haan, bhej dijiye", ctx))
    ctx.state["pending_preauth"] = pending  # the model retries the same draft
    second = asyncio.run(save_preauth_draft("haan", ctx))

    assert first == first | {"status": "success", "preauth_ref": "PA-2001", "already_saved": False}
    assert second["already_saved"] is True
    assert saved[0]["idempotency_key"] == saved[1]["idempotency_key"]
    assert saved[0]["room_rent_per_day"] == 6000 and saved[0]["caller_said"] == "haan, bhej dijiye"
    assert "prepared_at" not in saved[0]
    assert ctx.state["preauths"] == ["PA-2001"] and ctx.state["pending_preauth"] is None


def test_a_corrected_draft_is_a_new_draft(monkeypatch):
    keys = []

    async def fake_insert(draft):
        keys.append(draft["idempotency_key"])
        return f"PA-{2000 + len(keys)}", True

    monkeypatch.setattr(preauth.db, "insert_preauth", fake_insert)
    ctx = _prepared_ctx()
    asyncio.run(save_preauth_draft("haan", ctx))
    _prepare(ctx, expected_days=5)
    asyncio.run(save_preauth_draft("haan", ctx))
    assert keys[0] != keys[1] and ctx.state["preauths"] == ["PA-2001", "PA-2002"]


def test_database_down_keeps_the_draft_and_points_to_the_desk(monkeypatch):
    async def broken(draft):
        raise ConnectionError("Cloud SQL unreachable")

    monkeypatch.setattr(preauth.db, "insert_preauth", broken)
    ctx = _prepared_ctx()
    result = asyncio.run(save_preauth_draft("haan", ctx))
    assert result["status"] == "error" and "insurance desk" in result["ask_caller"]
    assert ctx.state["pending_preauth"]  # kept, so it can be tried again


def test_family_hears_the_desk_decision(monkeypatch):
    async def fake_latest(limit=20, status=None, refs=None):
        assert refs == ["PA-2001"]
        return [{"draft": "PA-2001", "status": "returned", "reviewed_by": "Officer A. Sen",
                 "review_note": "doctor's admission note missing"}]

    monkeypatch.setattr(preauth.db, "latest_preauths", fake_latest)
    ctx = _Ctx()
    ctx.state["preauths"] = ["PA-2001"]
    result = asyncio.run(preauth_status(ctx))
    assert result["drafts"][0]["note"] == "doctor's admission note missing"
    assert asyncio.run(preauth_status(_Ctx()))["status"] == "error"  # nothing saved on this call


# --- the desk --------------------------------------------------------------------------


def test_desk_sees_a_card_ready_to_check(monkeypatch):
    async def fake_latest(limit=20, status=None, refs=None):
        assert status == "draft"
        return [{
            "draft": "PA-2001", "status": "draft", "member_name": "Ramesh Kumar Das",
            "insurer": "Care Health Insurance Ltd", "plan_name": "Care Supreme", "policy_number": "SMP71234567",
            "sum_insured": 500_000, "hospital": "City Hospital Kolkata", "admission_date": dt.date(2026, 12, 5),
            "diagnosis": "dengue", "treatment": "medical management", "treating_doctor": None,
            "room_type": "single private", "room_rent_per_day": 6000, "expected_days": 4,
            "hospital_estimate": 150_000, "family_share_estimate": 25_000,
            "estimate": {"eligible_room_rent_per_day": 5000}, "claim_ref": "CLM-1001",
            "caller_said": "haan, bhej dijiye", "created_at": dt.datetime(2026, 12, 6, 6, 0, tzinfo=UTC),
            "reviewed_by": None, "review_note": None,
        }]

    monkeypatch.setattr(desk.db, "latest_preauths", fake_latest)
    card = asyncio.run(desk.preauth_drafts())["drafts"][0]
    assert card["room"] == "single private, ₹6,000/day" and card["eligible_room_rent_per_day"] == "₹5,000"
    assert card["hospital_estimate"] == "₹1,50,000" and card["sum_insured"] == "₹5,00,000"
    assert card["prepared_at"] == "06 Dec 2026 11:30 IST"


def test_desk_review_maps_actions_and_refuses_bad_input(monkeypatch):
    calls = []

    async def fake_set(draft_id, status, reviewed_by, note=""):
        calls.append((draft_id, status, reviewed_by, note))
        return {"status": "success"}

    monkeypatch.setattr(desk.db, "set_preauth_status", fake_set)
    asyncio.run(desk.review_preauth("PA-2001", "approve", "Officer A. Sen"))
    asyncio.run(desk.review_preauth("pa 2002", "return", "Officer A. Sen", "doctor's note missing"))
    assert calls == [(2001, "submitted", "Officer A. Sen", ""), (2002, "returned", "Officer A. Sen", "doctor's note missing")]

    assert asyncio.run(desk.review_preauth("PA-2001", "delete", "A"))["status"] == "error"
    assert asyncio.run(desk.review_preauth("PA-2001", "approve", " "))["status"] == "error"  # who decided?
    assert asyncio.run(desk.review_preauth("PA-2001", "return", "A"))["status"] == "error"  # why returned?
    assert len(calls) == 2


def test_both_agents_have_the_pre_auth_tools():
    from bima_buddy.agent import root_agent as voice
    from claims_desk.agent import root_agent as desk_agent

    def names(agent):
        return {getattr(t, "__name__", getattr(t, "name", None)) for t in agent.tools}

    assert {"prepare_preauth", "save_preauth_draft", "preauth_status"} <= names(voice)
    assert {"preauth_drafts", "review_preauth"} <= names(desk_agent)
