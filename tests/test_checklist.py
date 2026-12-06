"""Checks the document checklist email: address handling, the email built,
the spoken-yes guard, sending once, and the chat capture. No Gmail, no model.

Run:
    pytest tests/test_checklist.py -v
"""

import asyncio
import time
from types import SimpleNamespace

from google.genai import types

from bima_buddy import callbacks
from bima_buddy.tools import checklist
from bima_buddy.tools.checklist import (
    clean_email,
    find_email,
    prepare_checklist_email,
    send_checklist_email,
    spell_email,
)

CARD = {"insurer": "Care Health Insurance Ltd", "plan_name": "Care Supreme", "policy_number": "SMP71234567",
        "member_name": "Ramesh Kumar Das", "tpa_helpline": "1800-102-4488"}


class _Ctx:
    def __init__(self, **state):
        self.state = {"ecard": dict(CARD)} | state
        self.session = SimpleNamespace(id="session-1")
        self.user_id = "user-1"


def _prepared(seconds_ago=10.0, **state):
    ctx = _Ctx(**state)
    assert prepare_checklist_email("cashless", ctx, email="ramesh.das@gmail.com", language="Hindi")["status"] == "success"
    ctx.state["pending_email"]["prepared_at"] = time.time() - seconds_ago
    return ctx


# --- addresses -------------------------------------------------------------------------


def test_spoken_addresses_are_cleaned_and_spelled_back():
    assert clean_email("Ramesh Das at gmail dot com") == "rameshdas@gmail.com"
    assert clean_email("ramesh at the rate yahoo dot co dot in") == "ramesh@yahoo.co.in"
    assert spell_email("ram.das_1@gmail.com") == "r a m dot d a s underscore 1 at gmail dot com"
    assert find_email("my mail: Ramesh.Das@Gmail.com thanks") == "ramesh.das@gmail.com"
    assert find_email("no address here") is None


def test_a_bad_address_asks_the_family_to_type_it():
    result = prepare_checklist_email("cashless", _Ctx(), email="ramesh at gmail")
    assert result["status"] == "error" and "chat box" in result["ask_caller"]


def test_the_typed_address_is_used_when_none_is_said():
    ctx = _Ctx(family_email="family@example.com")
    result = prepare_checklist_email("both", ctx)
    assert result["status"] == "success" and ctx.state["pending_email"]["to"] == "family@example.com"
    assert result["read_back"]["documents"] == len(checklist.CHECKLISTS["cashless"]) + len(
        checklist.CHECKLISTS["reimbursement"])


def test_unknown_claim_type_is_asked_again():
    assert prepare_checklist_email("free food", _Ctx(), email="a@b.com")["status"] == "error"


# --- the email --------------------------------------------------------------------------


def test_the_email_has_the_list_the_references_and_no_full_policy_number():
    ctx = _Ctx(claims=[{"claim_ref": "CLM-1001", "hospital": "AMRI Dhakuria"}], preauths=["PA-2002"],
               handoffs=[{"ticket": "HO-505"}])
    prepare_checklist_email("reimbursement", ctx, email="a@b.com", language="bengali")
    email = ctx.state["pending_email"]
    assert email["subject"] == "Swasthya-Bima Buddy: documents for your reimbursement claim (Ramesh Kumar Das)"
    body = email["body"]
    assert body.startswith(checklist.GREETING["Bengali"])
    assert "CLM-1001" in body and "PA-2002" in body and "HO-505" in body
    assert "Original discharge summary" in body and "Pre-authorisation form" not in body
    assert "Policy number ending in: 4567" in body and "SMP71234567" not in body
    assert "1800-102-4488" in body


# --- guard and sending ---------------------------------------------------------------


def test_guard_needs_a_read_back_a_pause_and_a_yes():
    tool = SimpleNamespace(name="send_checklist_email")
    assert "prepare_checklist_email" in callbacks.require_spoken_yes(tool, {"caller_confirmation": "haan"}, _Ctx())["error_message"]
    assert "Blocked" in callbacks.require_spoken_yes(tool, {"caller_confirmation": "haan"}, _prepared(0.1))["error_message"]
    assert "checklist" in callbacks.require_spoken_yes(tool, {"caller_confirmation": "না"}, _prepared())["error_message"]
    assert callbacks.require_spoken_yes(tool, {"caller_confirmation": "হ্যাঁ, পাঠান"}, _prepared()) is None


def test_sends_exactly_the_prepared_email_once(monkeypatch):
    sent = []
    monkeypatch.setattr(checklist.gmail, "send_email", lambda to, subject, body: sent.append((to, subject, body)) or "m1")
    ctx = _prepared()
    pending = dict(ctx.state["pending_email"])
    first = asyncio.run(send_checklist_email("haan", ctx))
    ctx.state["pending_email"] = pending  # the model retries the same email
    second = asyncio.run(send_checklist_email("haan", ctx))

    assert first["status"] == "success" and first["already_sent"] is False and second["already_sent"] is True
    assert sent == [(pending["to"], pending["subject"], pending["body"])]
    assert ctx.state["emails_sent"][0]["message_id"] == "m1" and ctx.state["pending_email"] is None


def test_gmail_down_points_to_the_desk_and_keeps_the_email(monkeypatch):
    def broken(*_):
        raise ConnectionError("gmail unreachable")

    monkeypatch.setattr(checklist.gmail, "send_email", broken)
    ctx = _prepared()
    result = asyncio.run(send_checklist_email("haan", ctx))
    assert result["status"] == "error" and "insurance desk" in result["ask_caller"]
    assert ctx.state["pending_email"]


def test_at_most_three_emails_per_call():
    ctx = _Ctx(emails_sent=[{"key": str(i)} for i in range(3)])
    assert prepare_checklist_email("cashless", ctx, email="a@b.com")["status"] == "error"


# --- chat capture and wiring --------------------------------------------------------


def test_a_typed_email_in_the_chat_is_kept():
    ctx = SimpleNamespace(state={}, user_content=types.Content(role="user", parts=[types.Part(text="Ramesh.Das@gmail.com")]))
    reply = asyncio.run(callbacks.handle_chat_upload(ctx))
    assert ctx.state["family_email"] == "ramesh.das@gmail.com"
    assert "r a m e s h dot d a s at gmail dot com" in reply.parts[0].text


def test_voice_agent_has_the_checklist_tools():
    from bima_buddy.agent import root_agent

    names = {getattr(t, "__name__", getattr(t, "name", None)) for t in root_agent.tools}
    assert {"prepare_checklist_email", "send_checklist_email"} <= names


def test_an_expired_sign_in_is_read_again_from_secret_manager(monkeypatch):
    from google.auth.exceptions import RefreshError

    from bima_buddy import gmail

    calls, reloads = [], []

    def fake_send(raw):
        calls.append(raw)
        if len(calls) == 1:
            raise RefreshError("invalid_grant: Token has been expired or revoked.")
        return "m2"

    monkeypatch.setattr(gmail, "_token", lambda: {"sender": "buddy@example.com"})
    monkeypatch.setattr(gmail, "_send", fake_send)
    monkeypatch.setattr(gmail, "_reload_token", lambda: reloads.append(1))
    assert gmail.send_email("a@b.com", "s", "b") == "m2"
    assert len(calls) == 2 and reloads == [1]
