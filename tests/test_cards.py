"""Tests for the A2UI pre-auth cards (claims_desk/cards.py). No model, no database.

Run: pytest tests/test_cards.py -v
"""

import asyncio
import datetime as dt
import json
from types import SimpleNamespace

from google.adk.a2a import _compat
from google.genai import types

from bima_buddy import config
from claims_desk import cards
from claims_desk import tools as desk

# Every component the cards use must be in Gemini Enterprise's v0.9 catalog.
GE_CATALOG_COMPONENTS = {"Card", "Column", "Row", "Text", "Button", "TextField", "Divider"}

DRAFT = {
    "draft": "PA-2003", "status": "draft", "patient": "Ramesh Kumar Das",
    "insurer": "Care Health Insurance Ltd", "plan": "Care Supreme", "policy_number": "SMP71234567",
    "sum_insured": "₹5,00,000", "hospital": "City Hospital Kolkata", "admission_date": "2026-12-05",
    "diagnosis": "dengue", "treatment": "medical management", "treating_doctor": None,
    "room": "single private, ₹6,000/day", "expected_days": 4, "hospital_estimate": "₹1,50,000",
    "family_share_estimate": "₹25,000", "eligible_room_rent_per_day": "₹5,000", "room_rent_limit": None,
    "claim_ref": "CLM-1001", "family_said": "haan, bhej dijiye", "prepared_at": "06 Dec 2026 11:30 IST",
    "reviewed_by": None, "review_note": None,
}


def _components(messages):
    return next(m["updateComponents"]["components"] for m in messages if "updateComponents" in m)


def test_a_draft_card_is_valid_v0_9_with_two_boxes_and_two_buttons():
    messages = cards.preauth_card(DRAFT)
    assert [next(k for k in m if k != "version") for m in messages] == ["createSurface", "updateComponents", "updateDataModel"]
    assert all(m["version"] == "v0.9" for m in messages)
    surface = messages[0]["createSurface"]
    assert surface["catalogId"] == cards.CATALOG_ID and surface["surfaceId"].startswith("preauth-PA-2003-")
    assert all(next(v for k, v in m.items() if k != "version")["surfaceId"] == surface["surfaceId"] for m in messages)

    components = _components(messages)
    ids = {c["id"] for c in components}
    assert "root" in ids and len(ids) == len(components)  # a root, no duplicate IDs
    assert {c["component"] for c in components} <= GE_CATALOG_COMPONENTS
    for c in components:  # every child reference exists
        for child in ([c["child"]] if "child" in c else []) + c.get("children", []):
            assert child in ids

    assert any("**Doctor:** -" in c.get("text", "") for c in components)  # empty fields show "-", not None
    buttons = {c["action"]["event"]["name"]: c["action"]["event"]["context"] for c in components if c["component"] == "Button"}
    assert set(buttons) == {"approve_preauth", "return_preauth"}
    assert buttons["approve_preauth"] == {"draft": "PA-2003", "officer": {"path": "/officer"}, "note": {"path": "/note"}}
    assert messages[2]["updateDataModel"]["value"] == {"officer": "", "note": ""}


def test_a_decided_draft_shows_the_decision_and_no_buttons():
    messages = cards.preauth_card({**DRAFT, "status": "returned", "reviewed_by": "A. Sen", "review_note": "doctor's note missing"})
    components = _components(messages)
    assert not {"Button", "TextField"} & {c["component"] for c in components}
    assert any("A. Sen" in c.get("text", "") and "doctor's note missing" in c.get("text", "") for c in components)
    assert len(messages) == 2  # no data model to fill in


def test_each_card_is_a_new_surface_and_at_most_five():
    assert cards.preauth_card(DRAFT)[0] != cards.preauth_card(DRAFT)[0]  # asking twice never reuses a surface
    assert len(cards.preauth_cards([DRAFT] * 8)) == 5 * 3


def test_tool_results_with_cards_go_out_as_a2ui_parts():
    messages = cards.preauth_card(DRAFT)
    part = types.Part(function_response=types.FunctionResponse(name="preauth_drafts", response={"status": "success", "a2ui": messages}))
    parts = cards.with_a2ui_cards(part)
    assert len(parts) == 3
    assert _compat.part_metadata(parts[0])["mimeType"] == "application/json+a2ui"
    assert _compat.data_part_dict(parts[1])["updateComponents"]["surfaceId"] == messages[1]["updateComponents"]["surfaceId"]

    text = cards.with_a2ui_cards(types.Part(text="Two drafts are waiting."))  # everything else as before
    assert _compat.is_text_part(text) and _compat.part_text(text) == "Two drafts are waiting."


def _click(name, **context):
    message = {"version": "v0.9", "action": {"name": name, "surfaceId": "preauth-PA-2003-abc", "sourceComponentId": "approve",
                                             "timestamp": "2026-12-22T12:00:00Z", "context": {"draft": "PA-2003", **context}}}
    # How ADK hands an A2A data part to the agent.
    blob = b"<a2a_datapart_json>" + json.dumps(message).encode() + b"</a2a_datapart_json>"
    return types.Content(role="user", parts=[types.Part(inline_data=types.Blob(data=blob, mime_type="text/plain"))])


def test_a_button_click_is_read_and_ordinary_messages_are_not():
    assert cards.card_action(_click("approve_preauth", officer="A. Sen", note=""))["name"] == "approve_preauth"
    assert cards.card_action(types.Content(role="user", parts=[types.Part(text="Show pre-auth drafts")])) is None
    assert cards.card_action(None) is None


def test_clicks_run_review_preauth_without_the_model(monkeypatch):
    calls = []

    async def fake_set(draft_id, status, reviewed_by, note=""):
        calls.append((draft_id, status, reviewed_by, note))
        return {"status": "success", "draft": f"PA-{draft_id}", "from": "draft", "to": status}

    monkeypatch.setattr(desk.db, "set_preauth_status", fake_set)

    def run(content):
        reply = asyncio.run(cards.on_card_action(SimpleNamespace(user_content=content)))
        return reply.parts[0].text if reply else None

    assert "approved by A. Sen" in run(_click("approve_preauth", officer="A. Sen", note=""))
    assert "doctor's note missing" in run(_click("return_preauth", officer="A. Sen", note="doctor's note missing"))
    assert "not changed" in run(_click("approve_preauth", officer="", note=""))  # name box left empty
    assert "not changed" in run(_click("return_preauth", officer="A. Sen", note=""))  # a return needs a note
    assert calls == [(2003, "submitted", "A. Sen", ""), (2003, "returned", "A. Sen", "doctor's note missing")]
    assert run(types.Content(role="user", parts=[types.Part(text="Approve PA-2003")])) is None  # typed: the model handles it


def test_cards_are_added_only_on_the_a2a_desk(monkeypatch):
    async def fake_latest(limit=20, status=None, refs=None):
        return [{
            "draft": "PA-2003", "status": "draft", "member_name": "Ramesh Kumar Das", "insurer": "Care Health Insurance Ltd",
            "plan_name": "Care Supreme", "policy_number": "SMP71234567", "sum_insured": 500_000,
            "hospital": "City Hospital Kolkata", "admission_date": dt.date(2026, 12, 5), "diagnosis": "dengue",
            "treatment": "medical management", "treating_doctor": None, "room_type": "single private",
            "room_rent_per_day": 6000, "expected_days": 4, "hospital_estimate": 150_000, "family_share_estimate": 25_000,
            "estimate": {}, "claim_ref": None, "caller_said": "haan", "created_at": dt.datetime(2026, 12, 6, tzinfo=dt.UTC),
            "reviewed_by": None, "review_note": None,
        }]

    monkeypatch.setattr(desk.db, "latest_preauths", fake_latest)
    for flag, expected in (("false", False), ("true", True)):
        monkeypatch.setenv("A2UI_CARDS", flag)
        config.get_settings.cache_clear()
        assert ("a2ui" in asyncio.run(desk.preauth_drafts())) is expected
    config.get_settings.cache_clear()


def test_desk_agent_handles_clicks_first():
    from claims_desk.agent import root_agent

    assert root_agent.before_agent_callback is cards.on_card_action
