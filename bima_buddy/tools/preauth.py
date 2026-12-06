"""Cashless pre-authorisation draft: Buddy fills the request, a person sends it.

For a cashless admission the hospital's insurance desk sends the insurer or
TPA a pre-authorisation request: who the patient is, the policy, why they
are admitted, the planned treatment, room, expected stay and the hospital's
cost estimate. Families wait hours at the desk while this is put together.
Buddy collects it on the call, so the desk only has to check it.

Three tools, the same pattern as the claim:

  1. prepare_preauth(...)
     Takes the policy from the e-card (session state), checks the details,
     works out the family's likely share with the estimator (code, not the
     model), and keeps the draft as "pending". Returns what to read back.
  2. save_preauth_draft(caller_confirmation)
     Saves exactly what was read back to Cloud SQL as a draft (PA-2001 ...).
     Guarded by require_spoken_yes (callbacks.py): a read-back, a pause and
     a clear yes in the caller's language first.
  3. preauth_status()
     Tells the family what the desk did with their draft: still with the
     desk, submitted to the TPA, or returned (and why).

Nothing goes to the insurer from here: desk staff review the draft in the
Gemini Enterprise app (claims_desk) and submit it or return it.
"""

import datetime as dt
import hashlib
import time

from google.adk.tools import ToolContext

from .. import db
from .claims import _mask, today_in_india
from .ecard import parse_date
from .estimator import estimate_out_of_pocket

# What the family hears for each status the desk can set.
STATUS_FOR_FAMILY = {
    "draft": "with the hospital insurance desk for checking",
    "submitted": "submitted to the TPA / insurer; they will reply to the hospital",
    "returned": "returned by the desk; see the note",
}


def rupees(amount) -> str | None:
    """1234567 -> '₹12,34,567' (Indian grouping, as families and desks say it)."""
    if amount is None:
        return None
    digits = str(int(amount))
    head, tail = digits[:-3], digits[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return "₹" + ",".join(groups + [tail])


# Used only when the room-rent limit is not known; the read-back says so.
ASSUMED_LIMIT_PCT = 1.0


def _limit_text(pct: float, cap: float, sum_insured: int, known: bool) -> str:
    """The room-rent limit the family share was worked out with, in words."""
    limits = []
    if pct > 0:
        limits.append(f"{pct:g}% of sum insured ({rupees(sum_insured * pct / 100)} per day)")
    if cap > 0:
        limits.append(f"cap {rupees(cap)} per day")
    text = " or ".join(limits) if limits else "no room-rent limit"
    return text if known else text + ", assumed: not checked in the policy wording"


def _whole_rupees(value) -> int | None:
    try:
        number = round(float(value))
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def prepare_preauth(
    diagnosis: str,
    planned_treatment: str,
    room_rent_per_day: float,
    expected_days: int,
    hospital_estimate: float,
    tool_context: ToolContext,
    hospital_name: str = "",
    admission_date: str = "",
    room_type: str = "",
    treating_doctor: str = "",
    room_rent_limit_pct_of_si: float = -1.0,
    room_rent_cap_per_day: float = 0.0,
    copay_pct: float = 0.0,
) -> dict:
    """Prepares a cashless pre-authorisation draft and returns what to read back.

    Call this when the family wants the cashless (pre-auth) request prepared
    for the hospital insurance desk. The e-card must be read first. Nothing
    is saved yet: read back the result, ask for a clear yes, and only then
    call save_preauth_draft.

    Args:
        diagnosis: Why the patient is admitted, in the caller's words, for
            example "dengue" or "knee arthritis".
        planned_treatment: What the doctors plan, for example "medical
            management" or "knee replacement surgery".
        room_rent_per_day: Room rent per day the hospital charges, in rupees.
        expected_days: How many days the doctors expect the stay to be.
        hospital_estimate: The hospital's total cost estimate for the stay, in rupees.
        hospital_name: Hospital name. Leave empty to use the one from the claim
            already raised on this call.
        admission_date: Date of admission as YYYY-MM-DD. Leave empty to use the
            one from the claim already raised on this call.
        room_type: For example "single private", "twin sharing", "general ward".
        treating_doctor: The treating doctor's name, if the family knows it.
        room_rent_limit_pct_of_si: Room-rent limit per day as % of sum insured,
            from the Policy Expert. Pass 0 if the policy has NO room-rent limit.
            Leave out (-1) if not known: 1% is then assumed, and the read-back
            says it is an assumption.
        room_rent_cap_per_day: Fixed room-rent cap per day in rupees, if any.
        copay_pct: Co-pay percentage, if the policy has one.

    Returns:
        {"status": "success", "read_back": {...}, "next_step": str} or
        {"status": "error", "error_message": str, "ask_caller": str}.
    """
    state = tool_context.state
    card = state.get("ecard") or {}
    if not card.get("policy_number"):
        return {
            "status": "error",
            "error_message": "No e-card in this session: the policy number is needed.",
            "ask_caller": "For the cashless request I need the policy e-card. Please attach a photo of it with the paperclip and press send.",
        }

    claim = (list(state.get("claims") or []) or [{}])[-1]  # the claim raised on this call, if any
    hospital_name = (hospital_name or claim.get("hospital") or "").strip()
    admission_date = admission_date or claim.get("admission_date") or ""
    diagnosis = (diagnosis or "").strip()
    planned_treatment = (planned_treatment or "").strip()
    rent, total = _whole_rupees(room_rent_per_day), _whole_rupees(hospital_estimate)
    days = int(expected_days or 0)

    missing = [
        name
        for name, ok in (
            ("hospital_name", hospital_name),
            ("diagnosis", diagnosis),
            ("planned_treatment", planned_treatment),
            ("room_rent_per_day", rent),
            ("expected_days", days > 0),
            ("hospital_estimate", total),
        )
        if not ok
    ]
    if missing:
        return {
            "status": "error",
            "error_message": f"Missing: {', '.join(missing)}.",
            "ask_caller": "Please tell me " + ", ".join(m.replace("_", " ") for m in missing) + ".",
        }
    if not 1 <= days <= 90:
        return {"status": "error", "error_message": f"{days} days is not a usual stay.",
                "ask_caller": "How many days do the doctors expect the patient to stay?"}
    if total < rent * days:
        return {
            "status": "error",
            "error_message": f"The estimate {rupees(total)} is less than the room rent alone ({rupees(rent)} x {days} days).",
            "ask_caller": "Please check the hospital's total estimate and the room rent per day.",
        }

    admitted = parse_date(admission_date)
    today = today_in_india()
    if admitted is None or not (today - dt.timedelta(days=60) <= admitted <= today + dt.timedelta(days=30)):
        return {
            "status": "error",
            "error_message": f"'{admission_date}' is not a usable admission date (today is {today}).",
            "ask_caller": "On which date was the patient admitted, or will be admitted?",
        }

    # The family's likely share, by the deterministic estimator. Everything in
    # the hospital's estimate besides the room is treated as linked to the room
    # category (proportionate deduction), so the share errs on the high side.
    sum_insured = card.get("sum_insured_rupees")
    limit_known = room_rent_limit_pct_of_si >= 0
    limit_pct = room_rent_limit_pct_of_si if limit_known else ASSUMED_LIMIT_PCT
    estimate = {}
    if sum_insured:
        estimate = estimate_out_of_pocket(
            sum_insured=sum_insured,
            room_rent_actual_per_day=rent,
            days=days,
            associated_charges=total - rent * days,
            room_rent_limit_pct_of_si=limit_pct,
            room_rent_cap_per_day=room_rent_cap_per_day,
            copay_pct=copay_pct,
        )
        if estimate.get("status") != "success":
            estimate = {}
        else:
            estimate["room_rent_limit"] = _limit_text(limit_pct, room_rent_cap_per_day, sum_insured, limit_known)

    pending = {
        "claim_ref": claim.get("claim_ref"),
        "insurer": card.get("insurer"),
        "plan_name": card.get("plan_name"),
        "policy_number": card["policy_number"],
        "member_name": card.get("member_name"),
        "sum_insured": sum_insured,
        "hospital": hospital_name,
        "admission_date": admitted.isoformat(),
        "diagnosis": diagnosis,
        "treatment": planned_treatment,
        "treating_doctor": treating_doctor.strip() or None,
        "room_type": room_type.strip() or None,
        "room_rent_per_day": rent,
        "expected_days": days,
        "hospital_estimate": total,
        "family_share_estimate": estimate.get("family_pays_estimate"),
        "estimate": estimate,
        "prepared_at": time.time(),
    }
    state["pending_preauth"] = pending
    read_back = {
        "patient": pending["member_name"],
        "insurer_and_plan": f"{pending['insurer']}, {pending['plan_name']}",
        "policy_number_ending_in": _mask(pending["policy_number"]),
        "hospital": hospital_name,
        "admission_date": admitted.strftime("%d %B %Y"),
        "diagnosis": diagnosis,
        "planned_treatment": planned_treatment,
        "room": f"{room_type or 'room'}, {rupees(rent)} per day",
        "expected_days": days,
        "hospital_estimate": rupees(total),
    }
    if pending["family_share_estimate"] is not None:
        read_back["family_share_estimate"] = f"{rupees(pending['family_share_estimate'])} (estimate only)"
        read_back["room_rent_limit_used"] = estimate["room_rent_limit"]
    return {
        "status": "success",
        "read_back": read_back,
        "next_step": (
            "Read this back to the caller in their language and ask: shall I send this "
            "cashless request to the hospital insurance desk, yes or no? Call "
            "save_preauth_draft only after a clear yes, passing the caller's exact words."
        ),
    }


async def save_preauth_draft(caller_confirmation: str, tool_context: ToolContext) -> dict:
    """Sends the pre-auth draft from prepare_preauth to the hospital insurance desk (saves it).

    Call this only after reading the prepare_preauth details back to the
    caller and hearing a clear yes ("haan", "হ্যাঁ", "yes").

    Args:
        caller_confirmation: The caller's exact words when they agreed, for
            example "haan, bhej dijiye".

    Returns:
        {"status": "success", "preauth_ref": "PA-2001", "already_saved": bool}
        or {"status": "error", "error_message": str, "ask_caller": str}.
    """
    pending = dict(tool_context.state.get("pending_preauth") or {})
    if not pending:
        return {"status": "error", "error_message": "No prepared pre-auth. Call prepare_preauth first."}

    session_id = tool_context.session.id
    # Same details -> same key (a retried call saves nothing new); a corrected
    # draft (any detail changed) is a new draft.
    details = [str(pending.get(k)) for k in ("policy_number", "hospital", "admission_date", "diagnosis",
                                             "treatment", "room_rent_per_day", "expected_days",
                                             "hospital_estimate")]
    key = hashlib.sha256("|".join([session_id, *details]).encode()).hexdigest()
    try:
        ref, new = await db.insert_preauth(
            {k: v for k, v in pending.items() if k != "prepared_at"}
            | {
                "idempotency_key": key,
                "session_id": session_id,
                "user_id": tool_context.user_id,
                "caller_said": caller_confirmation,
            }
        )
    except Exception as exc:  # database down, network, permissions
        return {
            "status": "error",
            "error_message": f"Could not save the pre-auth draft: {exc}",
            "ask_caller": (
                "I could not send the cashless request just now. Please give these details at the "
                "hospital insurance desk; I will also ask a claims officer to call you back."
            ),
        }

    tool_context.state["pending_preauth"] = None
    drafts = list(tool_context.state.get("preauths") or [])
    if ref not in drafts:
        drafts.append(ref)
    tool_context.state["preauths"] = drafts
    return {
        "status": "success",
        "preauth_ref": ref,
        "already_saved": not new,
        "say": (
            "Tell the caller the number slowly, that the hospital insurance desk will check it "
            "and send it to the TPA, and that the insurer decides; never promise approval."
        ),
    }


async def preauth_status(tool_context: ToolContext) -> dict:
    """Tells what the hospital insurance desk did with this family's pre-auth drafts.

    Call this when the family asks what happened to the cashless request.

    Returns:
        {"status": "success", "drafts": [{preauth_ref, status, meaning,
        reviewed_by, note}, ...]} or {"status": "error", "error_message": str}.
    """
    refs = list(tool_context.state.get("preauths") or [])
    if not refs:
        return {"status": "error", "error_message": "No pre-auth draft was saved on this call yet."}
    try:
        rows = await db.latest_preauths(limit=len(refs), refs=refs)
    except Exception as exc:
        return {"status": "error", "error_message": f"Could not read the pre-auth status: {exc}"}
    return {
        "status": "success",
        "drafts": [
            {
                "preauth_ref": r["draft"],
                "status": r["status"],
                "meaning": STATUS_FOR_FAMILY.get(r["status"], r["status"]),
                "reviewed_by": r["reviewed_by"],
                "note": r["review_note"],
            }
            for r in rows
        ],
    }
