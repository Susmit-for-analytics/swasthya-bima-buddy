"""Tools for the Claims Desk agent: the callback queue, recent claims and
cashless pre-auth drafts.

They read and update the same Cloud SQL tables the family's voice agent
writes (bima_buddy/db.py), so the desk sees a family's hand-off or claim the
moment Buddy saves it.
"""

from bima_buddy import db
from bima_buddy.config import get_settings
from bima_buddy.tools.claims import IST
from bima_buddy.tools.preauth import rupees as _rupees

from .cards import preauth_cards

# What desk staff say -> the hand-off status it moves to (see db.HANDOFF_MOVES).
ACTIONS = {"assign": "assigned", "called_back": "called_back", "close": "closed"}
# Desk decision on a pre-auth draft -> its status (see db.PREAUTH_MOVES).
PREAUTH_ACTIONS = {"approve": "submitted", "return": "returned"}


def _ticket_id(ticket: str) -> int | None:
    """'HO-501', 'ho 501' or '501' -> 501; None if it is not a ticket number."""
    digits = "".join(ch for ch in ticket or "" if ch.isdigit())
    return int(digits) if digits else None


async def open_handoffs() -> dict:
    """Lists the family callback requests that are not closed, most urgent first.

    Returns:
        {"status": "success", "count": int, "handoffs": [{ticket, priority,
        reason, status, assigned_to, language, callback_phone, requested_at,
        patient, insurer, plan, policy_number, claims, summary}, ...]}
        or {"status": "error", "error_message": str}.
    """
    try:
        rows = await db.latest_handoffs()
    except Exception as exc:
        return {"status": "error", "error_message": f"Could not read the callback queue: {exc}"}
    handoffs = []
    for h in rows:
        card = h["context"].get("ecard", {})
        handoffs.append(
            {
                "ticket": h["ticket"],
                "priority": h["priority"],
                "reason": h["reason"],
                "status": h["status"],
                "assigned_to": h["assigned_to"],
                "language": h["language"],
                "callback_phone": h["callback_phone"],
                "requested_at": h["created_at"].astimezone(IST).strftime("%d %b %Y %H:%M IST"),
                "patient": card.get("member_name"),
                "insurer": card.get("insurer"),
                "plan": card.get("plan_name"),
                "policy_number": card.get("policy_number"),
                "claims": h["context"].get("claims", []),
                "summary": h["summary"],
            }
        )
    return {"status": "success", "count": len(handoffs), "handoffs": handoffs}


async def update_handoff(ticket: str, action: str, officer: str = "") -> dict:
    """Moves a callback request along: assign it, mark it called back, or close it.

    Allowed: open -> assigned -> called_back -> closed (or close at any time).

    Args:
        ticket: The ticket number, for example "HO-501".
        action: "assign", "called_back" or "close".
        officer: For "assign": the claims officer's name.

    Returns:
        {"status": "success", "ticket", "from", "to"} or
        {"status": "error", "error_message": str}.
    """
    if action not in ACTIONS:
        return {"status": "error", "error_message": f"Action must be one of {sorted(ACTIONS)}."}
    handoff_id = _ticket_id(ticket)
    if handoff_id is None:
        return {"status": "error", "error_message": f"'{ticket}' is not a ticket number like HO-501."}
    if action == "assign" and not officer.strip():
        return {"status": "error", "error_message": "Say which officer to assign it to."}
    try:
        return await db.set_handoff_status(handoff_id, ACTIONS[action], assigned_to=officer.strip() or None)
    except Exception as exc:
        return {"status": "error", "error_message": f"Could not update {ticket}: {exc}"}


async def recent_claims(limit: int = 10) -> dict:
    """Lists the latest claim intimations the families made through Buddy.

    Args:
        limit: How many, newest first (1 to 50).

    Returns:
        {"status": "success", "claims": [{claim_ref, insurer, plan, hospital,
        admission_date, reason, family_said, status, intimated_at}, ...]}
        or {"status": "error", "error_message": str}.
    """
    try:
        rows = await db.latest_claims(max(1, min(int(limit), 50)))
    except Exception as exc:
        return {"status": "error", "error_message": f"Could not read the claims: {exc}"}
    return {
        "status": "success",
        "claims": [
            {
                "claim_ref": c["claim_ref"],
                "insurer": c["insurer"],
                "plan": c["plan_name"],
                "hospital": c["hospital"],
                "admission_date": c["admission_date"].isoformat(),
                "reason": c["reason"],
                "family_said": c["caller_said"],
                "status": c["status"],
                "intimated_at": c["created_at"].astimezone(IST).strftime("%d %b %Y %H:%M IST"),
            }
            for c in rows
        ],
    }


async def preauth_drafts(status: str = "draft", limit: int = 10) -> dict:
    """Lists the cashless pre-authorisation drafts families prepared with Buddy.

    Each draft is ready to send to the TPA / insurer once a desk officer has
    checked it.

    Args:
        status: "draft" (waiting for the desk, the default), "submitted",
            "returned", or "all".
        limit: How many, newest first (1 to 50).

    Returns:
        {"status": "success", "count": int, "drafts": [{draft, status, patient,
        insurer, plan, policy_number, sum_insured, hospital, admission_date,
        diagnosis, treatment, treating_doctor, room, expected_days,
        hospital_estimate, family_share_estimate, eligible_room_rent_per_day,
        room_rent_limit,
        claim_ref, family_said, prepared_at, reviewed_by, review_note}, ...]}
        or {"status": "error", "error_message": str}.
    """
    if status not in {"draft", "submitted", "returned", "all"}:
        return {"status": "error", "error_message": "Status must be draft, submitted, returned or all."}
    try:
        rows = await db.latest_preauths(max(1, min(int(limit), 50)), None if status == "all" else status)
    except Exception as exc:
        return {"status": "error", "error_message": f"Could not read the pre-auth drafts: {exc}"}
    drafts = []
    for d in rows:
        estimate = d["estimate"] or {}
        drafts.append(
            {
                "draft": d["draft"],
                "status": d["status"],
                "patient": d["member_name"],
                "insurer": d["insurer"],
                "plan": d["plan_name"],
                "policy_number": d["policy_number"],
                "sum_insured": _rupees(d["sum_insured"]),
                "hospital": d["hospital"],
                "admission_date": d["admission_date"].isoformat(),
                "diagnosis": d["diagnosis"],
                "treatment": d["treatment"],
                "treating_doctor": d["treating_doctor"],
                "room": f"{d['room_type'] or 'room'}, {_rupees(d['room_rent_per_day'])}/day",
                "expected_days": d["expected_days"],
                "hospital_estimate": _rupees(d["hospital_estimate"]),
                "family_share_estimate": _rupees(d["family_share_estimate"]),
                "eligible_room_rent_per_day": _rupees(estimate.get("eligible_room_rent_per_day")),
                "room_rent_limit": estimate.get("room_rent_limit"),
                "claim_ref": d["claim_ref"],
                "family_said": d["caller_said"],
                "prepared_at": d["created_at"].astimezone(IST).strftime("%d %b %Y %H:%M IST"),
                "reviewed_by": d["reviewed_by"],
                "review_note": d["review_note"],
            }
        )
    # Gemini Enterprise (A2A) draws these as cards with buttons (claims_desk/cards.py).
    result = {"status": "success", "count": len(drafts), "drafts": drafts}
    if get_settings().a2ui_cards:
        result["a2ui"] = preauth_cards(drafts)
    return result


async def review_preauth(draft: str, action: str, officer: str, note: str = "") -> dict:
    """Records the desk officer's decision on a pre-auth draft.

    "approve" marks it submitted to the TPA / insurer; "return" sends it back
    to the family (they hear the note when they ask Buddy). Only a draft can
    be reviewed, and only once.

    Args:
        draft: The draft number, for example "PA-2001".
        action: "approve" or "return".
        officer: The desk officer's name (recorded with the decision).
        note: For "return": what the family must fix or bring, for example
            "doctor's admission note missing".

    Returns:
        {"status": "success", "draft", "from", "to"} or
        {"status": "error", "error_message": str}.
    """
    if action not in PREAUTH_ACTIONS:
        return {"status": "error", "error_message": f"Action must be one of {sorted(PREAUTH_ACTIONS)}."}
    draft_id = _ticket_id(draft)
    if draft_id is None:
        return {"status": "error", "error_message": f"'{draft}' is not a draft number like PA-2001."}
    if not officer.strip():
        return {"status": "error", "error_message": "Say which officer is taking this decision."}
    if action == "return" and not note.strip():
        return {"status": "error", "error_message": "Say why it goes back to the family (the note they will hear)."}
    try:
        return await db.set_preauth_status(draft_id, PREAUTH_ACTIONS[action], officer.strip(), note.strip())
    except Exception as exc:
        return {"status": "error", "error_message": f"Could not update {draft}: {exc}"}
