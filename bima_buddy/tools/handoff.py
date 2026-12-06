"""Hand-off to a human claims officer: a callback request with a summary.

Buddy hands over when a person is needed: the caller asks for one, sounds
distressed, the policy likely does not cover the treatment, the wording does
not answer the question, the e-card photo keeps failing, or tools keep
failing. The request is saved in Cloud SQL (`handoffs` table) for the claims
desk, with a ticket number the family hears (HO-501).

The voice model chooses the reason and writes the summary; plain code sets
the priority from the reason (PRIORITY), checks the callback number, and
adds what the session already knows (e-card, claims) so the officer does
not have to ask the family again. If the database is down, the caller is
given the TPA helpline from the e-card instead.

The triggers that come from tool results (not from the caller's voice) are
in callbacks.py: watch_for_handoff, an after_tool_callback.
"""

import re

from google.adk.tools import ToolContext

from .. import db

# Reason -> priority, decided in code. "urgent" is called back first.
PRIORITY = {
    "distress": "urgent",          # crying, panic, anger, a medical emergency
    "asked_for_human": "high",     # the caller asked for a person
    "denial_risk": "high",         # the wording says it is not covered / excluded
    "not_in_wording": "normal",    # the policy wording does not answer the question
    "unclear_ecard": "normal",     # the e-card photo failed twice
    "tool_errors": "normal",       # three tool errors in a row
    "other": "normal",
}

FALLBACK_HELPLINE = "the claims helpline printed on your e-card, or the hospital's insurance desk"


def normalise_phone(text: str) -> str | None:
    """An Indian mobile number as 10 digits, or None if it is not one.

    Accepts spaces, dashes, +91, 91 or a leading 0: "+91 98300 12345" and
    "098300-12345" both give "9830012345". Indian mobiles start with 6 to 9.
    """
    digits = re.sub(r"\D", "", text or "")
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return digits if re.fullmatch(r"[6-9]\d{9}", digits) else None


def _context(state) -> dict:
    """What the session already knows, for the officer."""
    card = state.get("ecard") or {}
    keep = ("insurer", "plan_name", "policy_number", "member_name", "sum_insured_rupees", "tpa_name", "tpa_helpline")
    return {
        "ecard": {k: card.get(k) for k in keep if card.get(k)},
        "claims": [c["claim_ref"] for c in state.get("claims") or []],
        "preauths": list(state.get("preauths") or []),
        "pending_claim": bool(state.get("pending_claim")),
        "triggers_seen": state.get("handoff_triggers") or [],
    }


async def request_human_callback(
    reason: str,
    summary: str,
    language: str,
    tool_context: ToolContext,
    callback_phone: str = "",
) -> dict:
    """Asks a human claims officer to call the family back.

    Call this when the caller asks for a person, sounds very distressed, or
    agrees to a callback that a tool result suggested ("handoff_suggested").

    Args:
        reason: One of: distress, asked_for_human, denial_risk, not_in_wording,
            unclear_ecard, tool_errors, other.
        summary: 1 to 2 sentences in English for the officer: who is admitted
            where, what the family needs, and what you could not resolve.
        language: The caller's language: Hindi, Bengali, English or Hinglish.
        callback_phone: The 10-digit mobile number to call back. Empty if the
            caller did not give one. Calling again with the same reason and a
            corrected number updates the number on the same ticket.

    Returns:
        {"status": "success", "ticket": "HO-501", "priority": str,
        "already_requested": bool, "phone_read_back": str} or
        {"status": "error", "error_message": str, "ask_caller": str}.
    """
    reason = reason if reason in PRIORITY else "other"
    summary = (summary or "").strip()
    if not summary:
        return {
            "status": "error",
            "error_message": "Write a 1 to 2 sentence summary for the claims officer.",
        }

    phone = None
    if (callback_phone or "").strip():
        phone = normalise_phone(callback_phone)
        if phone is None:
            return {
                "status": "error",
                "error_message": f"'{callback_phone}' is not a 10-digit Indian mobile number.",
                "ask_caller": "Please tell me the mobile number again, slowly, digit by digit.",
            }

    state = tool_context.state
    try:
        ticket, new = await db.insert_handoff(
            {
                "session_id": tool_context.session.id,
                "user_id": tool_context.user_id,
                "reason": reason,
                "priority": PRIORITY[reason],
                "language": language,
                "callback_phone": phone,
                "summary": summary,
                "context": _context(state),
            }
        )
    except Exception as exc:  # database down, network, permissions
        helpline = (state.get("ecard") or {}).get("tpa_helpline") or FALLBACK_HELPLINE
        return {
            "status": "error",
            "error_message": f"Could not save the callback request: {exc}",
            "ask_caller": (
                f"I could not book the callback just now. Please call {helpline}; "
                "they can help you straight away."
            ),
        }

    handoffs = list(state.get("handoffs") or [])
    if ticket not in [h["ticket"] for h in handoffs]:
        handoffs.append({"ticket": ticket, "reason": reason, "priority": PRIORITY[reason]})
    state["handoffs"] = handoffs
    return {
        "status": "success",
        "ticket": ticket,
        "priority": PRIORITY[reason],
        "already_requested": not new,
        "phone_read_back": " ".join(phone) if phone else "",
        "say": (
            "Tell the caller a claims officer will call them back soon, and the "
            "ticket number slowly. Do not promise a time or an outcome. Then read "
            "phone_read_back digit by digit and ask if it is right; if the caller "
            "corrects it, call request_human_callback again with the same reason "
            "and the corrected number."
        ),
    }
