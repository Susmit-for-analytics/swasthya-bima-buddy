"""Tools for the Claims Desk agent: the callback queue and recent claims.

They read and update the same Cloud SQL tables the family's voice agent
writes (bima_buddy/db.py), so the desk sees a family's hand-off or claim the
moment Buddy saves it.
"""

from bima_buddy import db
from bima_buddy.tools.claims import IST

# What desk staff say -> the hand-off status it moves to (see db.HANDOFF_MOVES).
ACTIONS = {"assign": "assigned", "called_back": "called_back", "close": "closed"}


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
