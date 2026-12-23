"""Document checklist by email: the family gets the list of papers to collect.

Families lose days because a claim is short of one paper. Buddy emails the
right checklist (cashless or reimbursement) from its own Gmail account
(bima_buddy/gmail.py), with this call's claim, pre-auth and callback numbers.

Two tools, the same pattern as the claim:

  1. prepare_checklist_email(claim_type, email, language)
     Checks the address (said on the call, or typed earlier in the adk web
     chat), builds the whole email now, and keeps it as "pending". Returns
     the address spelled out, to read back.
  2. send_checklist_email(caller_confirmation)
     Sends exactly that email. Guarded by require_spoken_yes (callbacks.py):
     read-back, a pause and a clear yes first.

The email holds only fixed text from this file plus details already on the
call (e-card, reference numbers): the model cannot add free text to it.
At most MAX_EMAILS_PER_CALL emails per call.
"""

import asyncio
import hashlib
import re
import time

from google.adk.tools import ToolContext

from .. import gmail
from .claims import _mask

MAX_EMAILS_PER_CALL = 3
EMAIL_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._%+-]*@[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}$")
EMAIL_IN_TEXT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._%+-]*@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")

CHECKLISTS = {
    "cashless": [
        "Policy e-card (health card) of the patient",
        "Photo ID of the patient: Aadhaar, PAN, voter ID or passport",
        "Photo ID of the policyholder, if not the patient",
        "Doctor's note advising admission, with the diagnosis",
        "Test reports that support the diagnosis (blood tests, scans)",
        "Pre-authorisation form: the hospital insurance desk fills it; the patient or family signs it",
        "Accident cases only: MLC or FIR copy",
        "At discharge: check the final bill and discharge summary, sign them, and pay the "
        "non-payable items and any deduction the TPA tells the hospital",
    ],
    "reimbursement": [
        "Claim form, Part A signed by the policyholder; Part B filled and stamped by the hospital",
        "Policy e-card and photo ID (Aadhaar, PAN, voter ID or passport)",
        "Original discharge summary",
        "Original final hospital bill with item-wise break-up, and all payment receipts",
        "Pharmacy bills with the doctor's prescriptions",
        "Test reports with their bills",
        "Doctor's consultation papers and prescriptions",
        "Cancelled cheque or bank details (NEFT) of the policyholder",
        "KYC documents (PAN, Aadhaar) if the insurer asks for them",
        "Accident cases only: MLC or FIR copy",
        "Send them within the time limit in your policy wording (often 15 to 30 days after discharge)",
    ],
}
CLAIM_TYPES = {"cashless": ["cashless"], "reimbursement": ["reimbursement"],
               "both": ["cashless", "reimbursement"]}

LANGUAGES = {"hindi": "Hindi", "hinglish": "Hinglish", "bengali": "Bengali", "bangla": "Bengali",
             "english": "English"}
GREETING = {
    "Hindi": "नमस्ते! स्वास्थ्य-बीमा बडी की ओर से। आपके क्लेम के लिए नीचे दिए गए कागज़ तैयार रखिए।",
    "Hinglish": "Namaste! Swasthya-Bima Buddy ki taraf se. Aapke claim ke liye neeche diye gaye documents tayyar rakhiye.",
    "Bengali": "নমস্কার! স্বাস্থ্য-বিমা বাডি থেকে। আপনার ক্লেমের জন্য নিচের কাগজগুলো তৈরি রাখুন।",
    "English": "Hello from Swasthya-Bima Buddy. Please keep these documents ready for your claim.",
}
FOOTER = (
    "This checklist is general guidance. Your insurer, TPA or the hospital insurance desk may ask for more.\n"
    "Buddy does not approve claims: the insurer decides.\n"
    "Sent by Swasthya-Bima Buddy (a hackathon prototype). Please do not reply to this email."
)
SPOKEN = {"@": "at", ".": "dot", "-": "dash", "_": "underscore", "+": "plus"}


def find_email(text: str) -> str | None:
    """The first email address in a chat message, lower-cased."""
    match = EMAIL_IN_TEXT.search(text or "")
    return match.group(0).lower() if match else None


def clean_email(said: str) -> str:
    """'Ramesh Das at gmail dot com' -> 'rameshdas@gmail.com' (as heard on a call)."""
    text = (said or "").strip().lower()
    text = re.sub(r"\s+at\s+(the\s+rate\s+)?", "@", text)
    text = re.sub(r"\s+dot\s+", ".", text)
    return re.sub(r"\s+", "", text)


def spell_email(address: str) -> str:
    """'ram.das@gmail.com' -> 'r a m dot d a s at gmail dot com': the user part
    letter by letter (where mistakes hide), the domain as words."""
    user, _, domain = address.partition("@")
    spelled = " ".join(SPOKEN.get(ch, ch) for ch in user)
    return f"{spelled} at {' dot '.join(domain.split('.'))}"


def _references(state) -> list[str]:
    """The claim, pre-auth and callback numbers of this call, one line each, for the email."""
    lines = []
    for claim in state.get("claims") or []:
        lines.append(f"Claim intimation: {claim['claim_ref']} ({claim.get('hospital', '')})")
    for draft in state.get("preauths") or []:
        lines.append(f"Cashless pre-auth draft: {draft} (with the hospital insurance desk)")
    for handoff in state.get("handoffs") or []:
        lines.append(f"Callback from a claims officer: {handoff['ticket']}")
    return lines


def build_email(claim_types: list[str], language: str, state) -> tuple[str, str]:
    """Subject and body, from fixed text and what is already on the call."""
    card = state.get("ecard") or {}
    kind = " and ".join(claim_types)
    subject = f"Swasthya-Bima Buddy: documents for your {kind} claim"
    if card.get("member_name"):
        subject += f" ({card['member_name']})"

    parts = [GREETING[language], ""]
    if card:
        parts.append("Policy")
        for label, value in (("Insurer", card.get("insurer")), ("Plan", card.get("plan_name")),
                             ("Member", card.get("member_name")),
                             ("Policy number ending in", _mask(card.get("policy_number", "")) or None),
                             ("Claims helpline", card.get("tpa_helpline"))):
            if value:
                parts.append(f"  {label}: {value}")
        parts.append("")
    references = _references(state)
    if references:
        parts.append("Your reference numbers from this call")
        parts += [f"  {line}" for line in references]
        parts.append("")
    for claim_type in claim_types:
        parts.append(f"Documents for a {claim_type} claim")
        parts += [f"  [ ] {item}" for item in CHECKLISTS[claim_type]]
        parts.append("")
    parts.append(FOOTER)
    return subject, "\n".join(parts)


def prepare_checklist_email(
    claim_type: str,
    tool_context: ToolContext,
    email: str = "",
    language: str = "English",
) -> dict:
    """Prepares the document checklist email and returns the address to read back.

    Call this when the family wants the list of documents for the claim by
    email. Nothing is sent here: read the address back, ask, and only after a
    clear yes call send_checklist_email.

    Args:
        claim_type: "cashless", "reimbursement" or "both".
        email: The address the caller said. Leave empty to use the one they
            typed in the chat earlier.
        language: The caller's language: Hindi, Bengali, English or Hinglish
            (the greeting of the email; the document names stay English).

    Returns:
        dict: status, and on success "read_back" with the address spelled out;
        on error "ask_caller" with what to ask.
    """
    state = tool_context.state
    claim_types = CLAIM_TYPES.get((claim_type or "").strip().lower())
    if not claim_types:
        return {"status": "error", "error_message": 'claim_type must be "cashless", "reimbursement" or "both".',
                "ask_caller": "Is the claim cashless, or will you pay and claim the money back later?"}
    if len(state.get("emails_sent") or []) >= MAX_EMAILS_PER_CALL:
        return {"status": "error", "error_message": f"Already {MAX_EMAILS_PER_CALL} emails on this call.",
                "ask_caller": "I have already sent the checklist; please check the inbox and spam folder."}

    address = clean_email(email) if email.strip() else (state.get("family_email") or "")
    if not EMAIL_PATTERN.match(address):
        return {
            "status": "error",
            "error_message": f"No valid email address (got {address!r}).",
            "ask_caller": ("Please type your email address in the chat box and press send, "
                           "or spell it slowly for me."),
        }

    language = LANGUAGES.get((language or "").strip().lower(), "English")
    subject, body = build_email(claim_types, language, state)
    state["pending_email"] = {"to": address, "claim_type": " and ".join(claim_types), "language": language,
                              "subject": subject, "body": body, "prepared_at": time.time()}
    return {
        "status": "success",
        "read_back": {
            "email_spelled": spell_email(address),
            "checklist": " and ".join(claim_types),
            "documents": sum(len(CHECKLISTS[t]) for t in claim_types),
            "includes_references": _references(state),
        },
        "say": "Spell the address back slowly, then ask: shall I send the checklist to this email, yes or no?",
    }


async def send_checklist_email(caller_confirmation: str, tool_context: ToolContext) -> dict:
    """Sends the checklist email prepared by prepare_checklist_email.

    Only call this after reading the address back and hearing a clear yes.

    Args:
        caller_confirmation: The caller's exact words when they said yes.

    Returns:
        dict: status, "sent_to" and "already_sent" on success; on error
        "ask_caller" with what to tell the family.
    """
    state = tool_context.state
    pending = state.get("pending_email")
    if not pending:
        return {"status": "error", "error_message": "Nothing prepared. Call prepare_checklist_email first."}

    key = hashlib.sha256(f"{pending['to']}\n{pending['subject']}\n{pending['body']}".encode()).hexdigest()[:16]
    sent = list(state.get("emails_sent") or [])
    if key in [s["key"] for s in sent]:
        state["pending_email"] = None
        return {"status": "success", "sent_to": pending["to"], "already_sent": True}

    try:
        message_id = await asyncio.to_thread(gmail.send_email, pending["to"], pending["subject"], pending["body"])
    except Exception as exc:  # noqa: BLE001 - any failure: tell the family what to do instead
        return {
            "status": "error",
            "error_message": f"Email failed: {type(exc).__name__}",
            "ask_caller": ("I could not send the email just now. The hospital insurance desk has the same "
                           "document list; please ask them for it."),
        }

    sent.append({"key": key, "to": pending["to"], "message_id": message_id, "claim_type": pending["claim_type"]})
    state["emails_sent"] = sent
    state["pending_email"] = None
    return {"status": "success", "sent_to": pending["to"], "already_sent": False,
            "say": "Tell them it is sent and to check the spam folder if it is not in the inbox."}
