"""Ask the Claims Desk, over A2A, what happened with this family's requests.

The desk (Cloud Run service bima-desk-a2a, the same container as the Agent
Runtime desk) owns the human side of a case: whether a claims officer picked
up the callback ticket, what the desk decided on a pre-auth draft. The voice
agent does not read those decisions from the desk's tables; it asks the
desk's read-only case_status agent (claims_desk/case_status.py) over the A2A
protocol: one JSON-RPC call, "message/send" (A2A v0.3), to
DESK_A2A_URL/a2a/case_status.

What is sent: only this conversation's session ID, filled in by this code,
never by the model, so a caller cannot ask about another family's case. The
desk answers with JSON: claims, callback tickets and pre-auth drafts, each with
a plain meaning for the family.

Authentication: the desk is a private Cloud Run service. On Cloud Run this
code gets a Google ID token for the desk's URL from the metadata server (the
service account bima-buddy-sa needs roles/run.invoker on bima-desk-a2a).
Locally, a gcloud user login cannot mint one that way, so it falls back to
`gcloud auth print-identity-token`; a local desk (http://localhost) needs none.
"""

import asyncio
import json
import shutil
import subprocess
import uuid

import google.auth.transport.requests
import google.oauth2.id_token
import httpx
from google.adk.tools import ToolContext

from ..config import get_settings

TIMEOUT_SECONDS = 20

# The desk was reached, but this conversation has saved nothing yet.
NOTHING_YET = (
    "The desk was reached. No claim, callback or pre-auth has been saved in this "
    "conversation yet; requests from an earlier call are not shown here."
)


def _id_token(audience: str) -> str | None:
    """A Google ID token for the private desk service, or None for a local desk."""
    if audience.startswith(("http://localhost", "http://127.0.0.1")):
        return None
    try:
        return google.oauth2.id_token.fetch_id_token(google.auth.transport.requests.Request(), audience)
    except Exception:  # local gcloud user login
        gcloud = shutil.which("gcloud") or shutil.which("gcloud.cmd")
        return subprocess.check_output([gcloud, "auth", "print-identity-token"], text=True).strip()


def a2a_request(session_id: str) -> dict:
    """The A2A v0.3 JSON-RPC "message/send" body carrying only the session ID."""
    return {
        "jsonrpc": "2.0",
        "id": str(uuid.uuid4()),
        "method": "message/send",
        "params": {
            "message": {
                "role": "user",
                "messageId": str(uuid.uuid4()),
                "parts": [{"kind": "text", "text": session_id}],
            }
        },
    }


def _texts(node) -> list[str]:
    """Every text part in an A2A result (a Task with artifacts, or a Message)."""
    found = []
    if isinstance(node, dict):
        if node.get("kind") == "text" and isinstance(node.get("text"), str):
            found.append(node["text"])
        for value in node.values():
            found.extend(_texts(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(_texts(value))
    return found


def desk_answer(response: dict) -> dict:
    """The desk's JSON answer from an A2A JSON-RPC response."""
    if "error" in response:
        return {"status": "error", "error_message": f"Desk error: {response['error'].get('message')}"}
    for text in reversed(_texts(response.get("result"))):
        try:
            answer = json.loads(text)
        except ValueError:
            continue
        if isinstance(answer, dict) and "status" in answer:
            if answer.get("nothing_yet"):
                answer["meaning"] = NOTHING_YET
            return answer
    return {"status": "error", "error_message": "The desk sent no case status."}


async def check_case_status(tool_context: ToolContext) -> dict:
    """Asks the hospital insurance desk what happened with this family's requests.

    Call this when the family asks whether a claims officer has picked up their
    callback request, what the desk decided on the cashless pre-auth request, or
    whether the claim intimation went through. It covers everything saved on
    this conversation.

    Returns:
        {"status": "success", "claims": [{claim_ref, hospital, meaning}],
        "callbacks": [{ticket, meaning, officer}], "preauths": [{preauth_ref,
        meaning, reviewed_by, note}], "nothing_yet": bool} or
        {"status": "error", "error_message": str}.
    """
    base = get_settings().desk_a2a_url
    if not base:
        return {"status": "error", "error_message": "The desk's address is not set (DESK_A2A_URL)."}
    try:
        token = await asyncio.to_thread(_id_token, base)
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
            reply = await client.post(
                f"{base.rstrip('/')}/a2a/case_status",
                json=a2a_request(tool_context.session.id),
                headers=headers,
            )
        reply.raise_for_status()
        return desk_answer(reply.json())
    except Exception as exc:
        return {"status": "error", "error_message": f"Could not reach the desk: {type(exc).__name__}"}
