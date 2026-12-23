"""Case status: what the desk tells a family about its own requests, over A2A.

The Claims Desk owns the human side of a case: who picked up a callback
ticket, what an officer decided on a pre-auth draft. The family's voice agent
(another service, on Cloud Run) asks the desk for it over the A2A protocol
instead of reading the desk's tables itself.

This is deliberately NOT the desk supervisor. The supervisor has staff tools
(approve or return a pre-auth, close a ticket); a family's words must never
reach them. case_status is a small agent with no model and no tools:
  input   one conversation's session ID (the voice tool sends it from code,
          never from what the caller said, so no one can ask about another
          family's case)
  output  JSON: that conversation's claims, callback tickets and pre-auth
          drafts, each with a plain meaning for the family (no phone numbers,
          no summaries, no internal notes beyond the note meant for them)

The desk serves it at /a2a/case_status next to the supervisor's /a2a/app
(desk_runtime/app/fast_api_app.py); the voice agent's tool is
bima_buddy/tools/case_status.py.
"""

import json
import re
from collections.abc import AsyncGenerator

from google.adk.agents import BaseAgent
from google.adk.agents.invocation_context import InvocationContext
from google.adk.events import Event
from google.genai import types

from bima_buddy import db

# ADK session IDs are UUIDs; anything else is refused before the database.
SESSION_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

CALLBACK_FOR_FAMILY = {
    "open": "waiting for a claims officer to pick it up",
    "assigned": "a claims officer has picked it up and will call back",
    "called_back": "the claims officer has called back",
    "closed": "closed",
}
PREAUTH_FOR_FAMILY = {
    "draft": "with the hospital insurance desk for checking",
    "submitted": "submitted to the TPA / insurer; they will reply to the hospital",
    "returned": "returned by the desk; see the note",
}
CLAIM_FOR_FAMILY = {"intimated": "the insurer has been informed"}


def case_summary(case: dict) -> dict:
    """Turns db.case_for_session() rows into what the family may be told."""
    return {
        "status": "success",
        "claims": [
            {"claim_ref": c["claim_ref"], "hospital": c["hospital"],
             "meaning": CLAIM_FOR_FAMILY.get(c["status"], c["status"])}
            for c in case["claims"]
        ],
        "callbacks": [
            {"ticket": h["ticket"], "meaning": CALLBACK_FOR_FAMILY.get(h["status"], h["status"]),
             "officer": h["assigned_to"] if h["status"] in ("assigned", "called_back") else None}
            for h in case["handoffs"]
        ],
        "preauths": [
            {"preauth_ref": p["preauth_ref"], "meaning": PREAUTH_FOR_FAMILY.get(p["status"], p["status"]),
             "reviewed_by": p["reviewed_by"], "note": p["review_note"] if p["status"] == "returned" else None}
            for p in case["preauths"]
        ],
        "nothing_yet": not (case["claims"] or case["handoffs"] or case["preauths"]),
    }


async def case_status_for(text: str) -> dict:
    """The case of the session ID in `text`, or an error."""
    session_id = text.strip().lower()
    if not SESSION_ID.fullmatch(session_id):
        return {"status": "error", "error_message": "Send only the conversation's session ID."}
    try:
        return case_summary(await db.case_for_session(session_id))
    except Exception as exc:
        return {"status": "error", "error_message": f"Could not read the case: {type(exc).__name__}"}


class CaseStatusAgent(BaseAgent):
    """Answers one session ID with that conversation's case, as JSON text. No model."""

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        """Reads the session ID sent by the voice agent and answers with that conversation's case (no model)."""
        parts = ctx.user_content.parts if ctx.user_content and ctx.user_content.parts else []
        result = await case_status_for("".join(p.text or "" for p in parts))
        yield Event(
            invocation_id=ctx.invocation_id,
            author=self.name,
            branch=ctx.branch,
            content=types.Content(
                role="model",
                parts=[types.Part(text=json.dumps(result, ensure_ascii=False, default=str))],
            ),
        )


case_status_agent = CaseStatusAgent(
    name="case_status",
    description=(
        "Read-only status of one family conversation: its claim intimations, callback "
        "tickets (picked up or not, by which officer) and cashless pre-auth drafts (what "
        "the desk decided, and its note for the family). Input: the conversation's "
        "session ID only. Output: JSON."
    ),
)
