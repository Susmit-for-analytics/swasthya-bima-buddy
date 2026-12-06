"""Claim intimation: tell the insurer about the hospitalisation, after a spoken yes.

Two tools, so nothing is saved before the family has heard it and agreed:

  1. prepare_claim(hospital_name, admission_date, reason)
     Takes the policy from the e-card (session state), checks the details, and
     keeps the claim as "pending". Returns what Buddy must read back.
  2. intimate_claim(caller_confirmation)
     Saves the pending claim to Cloud SQL and returns the claim number. It
     takes no claim details itself: what is saved is exactly what was read
     back.

A before_tool_callback (callbacks.py, require_spoken_yes) guards step 2. It
blocks the call unless a claim was prepared, at least MIN_READBACK_SECONDS
ago (so the model cannot prepare and save in one breath), and the caller's
own words in `caller_confirmation` are a clear yes in Hindi, Bengali,
English or Hinglish ("haan", "हाँ", "হ্যাঁ", "yes", "kar dijiye"), with no no.
"""

import datetime as dt
import hashlib
import re
import time

from google.adk.tools import ToolContext

from .. import db
from .ecard import parse_date

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))  # India has no daylight saving


def today_in_india() -> dt.date:
    """Today's date in India (Cloud Run's clock is UTC)."""
    return dt.datetime.now(IST).date()


# A read-back takes a few seconds to say; a confirmation sooner than this
# means the model did not wait for the caller.
MIN_READBACK_SECONDS = 3.0

# Words that make a clear yes, and words that cancel it. Roman (Hinglish),
# Devanagari and Bengali script, as the Live model may transcribe either.
YES_WORDS = {
    "haan", "han", "haa", "ha", "haanji", "ji", "jee", "yes", "yeah", "yep", "ok", "okay",
    "theek", "thik", "sahi", "correct", "sure", "confirm", "confirmed",
    "dijiye", "kijiye", "karo", "kardo", "kardijiye", "koro", "korun", "korte", "hyan", "hya",
    "हाँ", "हां", "हा", "जी", "ठीक", "सही", "करो", "कीजिए", "कीजिये", "दीजिए", "दीजिये",
    "হ্যাঁ", "হ্যা", "হাঁ", "ঠিক", "আচ্ছা", "করুন", "করো",
}
NO_WORDS = {
    "na", "nahi", "nahin", "nai", "no", "nope", "mat", "ruko", "ruk", "wait", "dont", "don't",
    "cancel", "stop", "later", "baad",
    "नहीं", "नही", "ना", "मत", "रुको", "रुकिए", "बाद",
    "না", "থামুন", "পরে",
}

# Split on spaces and punctuation only. (Python's \w would cut Hindi and
# Bengali words apart at their vowel signs: "हाँ" would become "ह".)
_SEPARATORS = r"[\s,.!?;:\"()\[\]।॥…-]+"


def caller_said_yes(words: str) -> bool:
    """True only for a clear yes: at least one yes word and no no word."""
    tokens = set(re.split(_SEPARATORS, (words or "").casefold())) - {""}
    return bool(tokens & YES_WORDS) and not (tokens & NO_WORDS)


def _mask(number: str) -> str:
    """Last 4 letters or digits only, for reading aloud: 'ending in 4567'.
    Separators are skipped: '.../00/000' gives '0000', not '/000'."""
    return "".join(ch for ch in (number or "") if ch.isalnum())[-4:]


def prepare_claim(hospital_name: str, admission_date: str, reason: str, tool_context: ToolContext) -> dict:
    """Prepares a claim intimation and returns what to read back to the caller.

    Call this when the family wants to inform the insurer about the
    hospitalisation (claim intimation). The e-card must be read first. Nothing
    is saved yet: read back the result, ask for a clear yes, and only then
    call intimate_claim.

    Args:
        hospital_name: Hospital where the patient is admitted, as the caller says it.
        admission_date: Date of admission as YYYY-MM-DD (convert "kal", "aaj",
            "parshu" to a date).
        reason: Why the patient is admitted, in the caller's words, for example
            "dengue" or "knee replacement".

    Returns:
        {"status": "success", "read_back": {...}, "next_step": str} or
        {"status": "error", "error_message": str, "ask_caller": str}.
    """
    card = tool_context.state.get("ecard") or {}
    if not card.get("policy_number"):
        return {
            "status": "error",
            "error_message": "No e-card in this session: the policy number is needed.",
            "ask_caller": "To raise the claim I need the policy e-card. Please attach a photo of it with the paperclip and press send.",
        }

    hospital_name = (hospital_name or "").strip()
    reason = (reason or "").strip()
    missing = [n for n, v in (("hospital_name", hospital_name), ("reason", reason)) if not v]
    if missing:
        return {
            "status": "error",
            "error_message": f"Missing: {', '.join(missing)}.",
            "ask_caller": "Please tell me the hospital name and why the patient is admitted.",
        }

    admitted = parse_date(admission_date or "")
    today = today_in_india()
    if admitted is None:
        return {
            "status": "error",
            "error_message": f"'{admission_date}' is not a date (expected YYYY-MM-DD).",
            "ask_caller": "On which date was the patient admitted?",
        }
    if not (today - dt.timedelta(days=60) <= admitted <= today + dt.timedelta(days=30)):
        return {
            "status": "error",
            "error_message": f"Admission date {admitted} is too far from today ({today}).",
            "ask_caller": "Please tell me the admission date again.",
        }

    pending = {
        "insurer": card.get("insurer"),
        "plan_name": card.get("plan_name"),
        "policy_number": card["policy_number"],
        "member_name": card.get("member_name"),
        "hospital": hospital_name,
        "admission_date": admitted.isoformat(),
        "reason": reason,
        "prepared_at": time.time(),
    }
    tool_context.state["pending_claim"] = pending
    return {
        "status": "success",
        "read_back": {
            "patient": pending["member_name"],
            "insurer_and_plan": f"{pending['insurer']}, {pending['plan_name']}",
            "policy_number_ending_in": _mask(pending["policy_number"]),
            "hospital": hospital_name,
            "admission_date": admitted.strftime("%d %B %Y"),
            "reason": reason,
        },
        "next_step": (
            "Read this back to the caller in their language and ask: shall I "
            "inform the insurer now, yes or no? Call intimate_claim only after "
            "a clear yes, passing the caller's exact words."
        ),
    }


async def intimate_claim(caller_confirmation: str, tool_context: ToolContext) -> dict:
    """Informs the insurer of the claim prepared by prepare_claim (saves it).

    Call this only after reading the prepare_claim details back to the caller
    and hearing a clear yes ("haan", "হ্যাঁ", "yes").

    Args:
        caller_confirmation: The caller's exact words when they agreed, for
            example "haan, kar dijiye".

    Returns:
        {"status": "success", "claim_ref": "CLM-1001", "already_registered": bool}
        or {"status": "error", "error_message": str, "ask_caller": str}.
    """
    pending = dict(tool_context.state.get("pending_claim") or {})
    if not pending:
        return {"status": "error", "error_message": "No prepared claim. Call prepare_claim first."}

    session_id = tool_context.session.id
    key = hashlib.sha256(
        "|".join([session_id, pending["policy_number"], pending["hospital"].casefold(), pending["admission_date"]]).encode()
    ).hexdigest()
    try:
        ref, new = await db.insert_claim(
            pending
            | {
                "idempotency_key": key,
                "session_id": session_id,
                "user_id": tool_context.user_id,
                "caller_said": caller_confirmation,
            }
        )
    except Exception as exc:  # database down, network, permissions
        helpline = (tool_context.state.get("ecard") or {}).get("tpa_helpline")
        return {
            "status": "error",
            "error_message": f"Could not save the claim: {exc}",
            "ask_caller": (
                "I could not register the claim just now. Please call the claims helpline"
                + (f" {helpline}" if helpline else " on the e-card")
                + " to inform the insurer today. I will also ask a claims officer to call you back."
            ),
        }

    tool_context.state["pending_claim"] = None
    claims = list(tool_context.state.get("claims") or [])
    if ref not in [c["claim_ref"] for c in claims]:
        claims.append({"claim_ref": ref, "hospital": pending["hospital"], "admission_date": pending["admission_date"]})
    tool_context.state["claims"] = claims
    return {
        "status": "success",
        "claim_ref": ref,
        "already_registered": not new,
        "say": "Tell the caller the claim number slowly, and that the insurer will review it; never promise approval.",
    }
