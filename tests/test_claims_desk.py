"""Checks the Claims Desk agent's tools and wiring. No database, no model calls.

Run:
    pytest tests/test_claims_desk.py -v
"""

import asyncio
import datetime as dt

from claims_desk import tools
from claims_desk.tools import open_handoffs, recent_claims, update_handoff

UTC = dt.timezone.utc


def test_open_handoffs_flattens_the_queue_for_staff(monkeypatch):
    async def fake_latest(limit=20, include_closed=False):
        return [
            {
                "ticket": "HO-501", "priority": "urgent", "reason": "distress", "status": "open",
                "assigned_to": None, "language": "Hindi", "callback_phone": "9000000001",
                "created_at": dt.datetime(2026, 12, 6, 5, 54, tzinfo=UTC),
                "summary": "In ICU, family panicking.",
                "context": {"ecard": {"member_name": "Ramesh Kumar Das", "insurer": "Care Health Insurance Ltd",
                                      "plan_name": "Care Supreme", "policy_number": "SMP71234567"},
                            "claims": ["CLM-1001"]},
            }
        ]

    monkeypatch.setattr(tools.db, "latest_handoffs", fake_latest)
    result = asyncio.run(open_handoffs())
    h = result["handoffs"][0]
    assert result["count"] == 1
    assert h["requested_at"] == "06 Dec 2026 11:24 IST"  # shown in India time
    assert h["patient"] == "Ramesh Kumar Das" and h["claims"] == ["CLM-1001"]


def test_update_handoff_maps_actions_to_statuses(monkeypatch):
    calls = []

    async def fake_set(handoff_id, status, assigned_to=None):
        calls.append((handoff_id, status, assigned_to))
        return {"status": "success"}

    monkeypatch.setattr(tools.db, "set_handoff_status", fake_set)
    asyncio.run(update_handoff("HO-501", "assign", "Officer A. Sen"))
    asyncio.run(update_handoff("ho 501", "called_back"))
    asyncio.run(update_handoff("501", "close"))
    assert calls == [(501, "assigned", "Officer A. Sen"), (501, "called_back", None), (501, "closed", None)]


def test_update_handoff_refuses_bad_input(monkeypatch):
    async def must_not_run(*args, **kwargs):
        raise AssertionError("database called with bad input")

    monkeypatch.setattr(tools.db, "set_handoff_status", must_not_run)
    assert asyncio.run(update_handoff("HO-501", "delete"))["status"] == "error"
    assert asyncio.run(update_handoff("ticket", "close"))["status"] == "error"
    assert asyncio.run(update_handoff("HO-501", "assign", ""))["status"] == "error"  # assign needs an officer


def test_database_errors_are_reported_not_raised(monkeypatch):
    async def broken(*args, **kwargs):
        raise ConnectionError("Cloud SQL unreachable")

    monkeypatch.setattr(tools.db, "latest_claims", broken)
    monkeypatch.setattr(tools.db, "latest_handoffs", broken)
    assert asyncio.run(recent_claims())["status"] == "error"
    assert asyncio.run(open_handoffs())["status"] == "error"


def test_claims_desk_routes_to_the_shared_specialists():
    from bima_buddy.policy_expert import policy_expert
    from claims_desk.agent import root_agent

    names = {getattr(t, "__name__", getattr(t, "name", None)) for t in root_agent.tools}
    assert names == {"open_handoffs", "update_handoff", "recent_claims", "preauth_drafts", "review_preauth",
                     "policy_expert", "estimate_out_of_pocket", "insights"}
    assert root_agent.model.model == "gemini-4-hydrogen"
    agent_tool = next(t for t in root_agent.tools if getattr(t, "name", None) == "policy_expert")
    assert agent_tool.agent is policy_expert  # the same Policy Expert the voice agent uses
