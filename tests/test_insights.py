"""Checks the Insights agent and its BigQuery loader. No BigQuery, no model calls.

Run:
    pytest tests/test_insights.py -v
"""

import asyncio
import datetime as dt
import importlib.util
from pathlib import Path

from google.adk.integrations.bigquery.config import WriteMode

from claims_desk.agent import root_agent
from claims_desk.insights import INSIGHTS_TOOLS, bigquery_toolset, insights_agent

ROOT = Path(__file__).resolve().parent.parent
UTC = dt.timezone.utc


def _loader():
    spec = importlib.util.spec_from_file_location("load_insights", ROOT / "scripts" / "load_insights.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_desk_routes_analytics_to_insights():
    names = [getattr(t, "name", None) for t in root_agent.tools]
    assert "insights" in names
    assert insights_agent.name == "insights"


def test_toolset_cannot_change_permanent_tables():
    toolset = bigquery_toolset()
    config = toolset._tool_settings
    # PROTECTED: SELECTs, plus temp objects in the session's anonymous dataset (detect_anomalies).
    assert config.write_mode == WriteMode.PROTECTED
    assert config.maximum_bytes_billed == 1_000_000_000
    assert config.compute_project_id == config.default_project_id


def test_toolset_exposes_only_the_analytics_tools():
    tools = asyncio.run(bigquery_toolset().get_tools())
    assert sorted(t.name for t in tools) == sorted(INSIGHTS_TOOLS)
    assert "search_catalog" not in INSIGHTS_TOOLS  # no browsing of other datasets


def test_prompt_names_the_dataset_and_the_complete_days_rule():
    text = insights_agent.instruction
    assert ".bima_insights.conversations" in text
    assert "CURRENT_DATE('Asia/Kolkata')" in text
    assert "synthetic" in text


def test_schema_has_no_personal_fields():
    columns = {f.name for f in _loader().SCHEMA}
    for personal in ("member_name", "patient", "callback_phone", "phone", "policy_number", "hospital", "summary"):
        assert personal not in columns


def test_synthetic_history_is_the_same_every_run_and_has_the_spike():
    loader = _loader()
    first, second = loader.synthetic_history(), loader.synthetic_history()
    assert [r["conversation_id"] for r in first] == [r["conversation_id"] for r in second]
    assert all(r["source"] == "synthetic" for r in first)

    per_day = {}
    for r in first:
        per_day[r["day"]] = per_day.get(r["day"], 0) + 1
    spike = per_day.pop(loader.SPIKE_DAY.isoformat())
    assert spike > 2 * (sum(per_day.values()) / len(per_day))


def test_live_rows_drop_names_phones_and_policy_numbers(monkeypatch):
    loader = _loader()

    async def fake_claims(limit):
        return [{"id": 1001, "insurer": "Care Health Insurance Ltd", "plan_name": "Care Supreme",
                 "hospital": "City Hospital Salt Lake", "admission_date": dt.date(2026, 12, 5),
                 "reason": "dengue", "caller_said": "Haan, kar dijiye.", "status": "intimated",
                 "created_at": dt.datetime(2026, 12, 6, 5, 22, tzinfo=UTC)}]

    async def fake_handoffs(limit, include_closed=False):
        return [{"id": 502, "reason": "denial_risk", "priority": "high", "language": "Bengali",
                 "callback_phone": "9800000002", "summary": "Father needs cosmetic surgery.",
                 "status": "closed", "created_at": dt.datetime(2026, 12, 6, 5, 56, tzinfo=UTC),
                 "context": {"ecard": {"member_name": "Arjun Mehta", "policy_number": "SMP-21-26-0045671",
                                       "insurer": "ICICI Lombard General Insurance",
                                       "plan_name": "Health AdvantEdge"}}}]

    async def fake_close():
        return None

    monkeypatch.setattr(loader.db, "latest_claims", fake_claims)
    monkeypatch.setattr(loader.db, "latest_handoffs", fake_handoffs)
    monkeypatch.setattr(loader.db, "close", fake_close)
    rows = asyncio.run(loader.live_rows())

    text = str(rows)
    for personal in ("Arjun Mehta", "SMP-21-26-0045671", "9800000002", "City Hospital", "cosmetic surgery."):
        assert personal not in text
    claim, handoff = rows
    assert claim["day"] == "2026-12-06" and claim["claim_intimated"] is True and claim["source"] == "live"
    assert handoff["handoff_reason"] == "denial_risk" and handoff["coverage_outcome"] == "not_covered"
    assert handoff["insurer"] == "ICICI Lombard General Insurance"
    assert set(claim) == {f.name for f in loader.SCHEMA}
