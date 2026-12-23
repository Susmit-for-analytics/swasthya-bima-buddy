"""Callbacks of the voice agent.

handle_chat_upload (before_agent_callback): lets the family attach the e-card
photo in the adk web chat.

require_spoken_yes (before_tool_callback): write tools (intimate_claim,
save_preauth_draft, send_checklist_email) run only after the details were read back and the
caller clearly said yes.

watch_for_handoff (after_tool_callback): spots, in tool results, when a
person should take over (e-card failing, tools failing, the policy likely
does not cover it, the wording has no answer) and adds "handoff_suggested"
to the result, so Buddy offers a callback from a claims officer.

In adk web, a call (phone button) carries only audio. A file attached with
the paperclip is sent as a normal chat message instead, even during a call,
and our Live voice model cannot answer chat messages. So this
before_agent_callback answers chat messages itself, before the model is
called:

  - photo attached: read it with the e-card reader (blur check, Gemini 3.8
    Flash, format checks) and reply in the chat with what was read. If it
    was readable, save it as the session artifact "ecard" (it shows in adk
    web's Artifacts tab); a blurry retake never replaces a good card. On the
    call, the caller then says "card bhej diya" and the read_ecard tool
    reads the same artifact.
  - PDF attached (policy schedule, hospital estimate, insurer letter): send
    it to bima-doc-ingest (Docling, parent/child chunks, Cloud SQL) and reply
    with what was read; on the call, ask_my_document answers from it.
  - text with an email address: keep it (state "family_email") for the
    checklist email, so nobody has to spell it on a noisy ward.
  - other text: reply that Buddy is a voice assistant (use the call button).

During a call (run_live) there is no chat message, so the callback returns
None and the voice agent runs as usual.
"""

import time

from google.adk.agents.callback_context import CallbackContext
from google.adk.tools import BaseTool, ToolContext
from google.genai import types

from .tools.checklist import find_email, spell_email
from .tools.claims import MIN_READBACK_SECONDS, caller_said_yes
from .tools.ecard import ECARD_ARTIFACT, read_photo, save_card_to_state
from .tools.my_document import DOCS_STATE, read_family_pdf

# Tools that change something outside the conversation (a database row, an
# email). They need a read-back and a spoken yes first. The hand-off
# is not one: a family in distress must never be asked to confirm twice.
# Each write tool -> the state key of what it saves (set by its prepare tool)
# and the question to ask again if the caller's answer was not a clear yes.
WRITE_TOOLS = {
    "intimate_claim": ("pending_claim", "prepare_claim", "shall I inform the insurer now, yes or no?"),
    "save_preauth_draft": (
        "pending_preauth",
        "prepare_preauth",
        "shall I send this cashless request to the hospital insurance desk, yes or no?",
    ),
    "send_checklist_email": (
        "pending_email",
        "prepare_checklist_email",
        "shall I send the checklist to this email, yes or no?",
    ),
}
# Slow lookups run once at a time: a caller who repeats the question while
# Buddy waits must not start a second lookup (and hear the answer twice).
SLOW_TOOLS = {"policy_expert"}
SLOW_TOOL_TIMEOUT_SECONDS = 90   # after this, a lookup counts as lost
STILL_CHECKING = "pending"

# Hand-off triggers from tool results.
ECARD_FAILURES_FOR_HANDOFF = 2   # photo refused or unreadable this many times
TOOL_ERRORS_FOR_HANDOFF = 3      # tool errors in a row
# The Policy Expert ends with this English line when the wording excludes
# the treatment or does not cover it (see POLICY_EXPERT_INSTRUCTION).
NOT_COVERED_MARK = "Coverage: not covered"

FIELD_LABELS = {
    "insurer": "Insurer",
    "plan_name": "Plan",
    "policy_number": "Policy number",
    "member_name": "Member",
    "member_id": "Member ID",
    "sum_insured": "Sum insured",
    "valid_from": "Valid from",
    "valid_to": "Valid to",
    "tpa_name": "TPA",
    "tpa_helpline": "Claims helpline",
}

VOICE_ONLY_REPLY = (
    "I am Swasthya-Bima Buddy, a voice assistant: press the call (phone) "
    "button to talk to me in Hindi, Bengali or English. To share your policy "
    "e-card, attach a photo of it here with the paperclip button and press send."
)

EMAIL_SAVED_REPLY = (
    "Email saved: {email} ({spelled}). On the call, ask Buddy to email the "
    "document checklist; Buddy reads the address back before sending."
)


def _reply(text: str) -> types.Content:
    return types.Content(role="model", parts=[types.Part(text=text)])


def _card_summary(result: dict) -> str:
    """The chat reply after an e-card photo: each field read, with a note on the ones to confirm."""
    lines = ["E-card read. Please check:"]
    for field, label in FIELD_LABELS.items():
        value = result["card"].get(field)
        if not value:
            continue
        flag = ""
        if field in result["please_confirm"]:
            reason = result["problems"].get(field, "not fully sure")
            flag = f"  (please confirm: {reason})"
        lines.append(f"- {label}: {value}{flag}")
    lines.append("")
    lines.append('On the call, say "card bhej diya" and Buddy will go through it with you.')
    return "\n".join(lines)


async def handle_chat_upload(callback_context: CallbackContext) -> types.Content | None:
    """before_agent_callback: answers chat messages (e-card photo or text).

    Returns:
        A reply (the voice model is then skipped), or None during a call.
    """
    message = callback_context.user_content
    if message is None or not message.parts:
        return None  # a voice call: let the Live agent run

    pdfs = [p for p in message.parts if p.inline_data and p.inline_data.mime_type == "application/pdf"]
    if pdfs:
        return _reply(await _read_pdf(callback_context, pdfs[-1].inline_data))

    photos = [
        p for p in message.parts
        if p.inline_data and (p.inline_data.mime_type or "").startswith("image/")
    ]
    if not photos:
        typed = " ".join(p.text for p in message.parts if p.text)
        email = find_email(typed)
        if email:
            callback_context.state["family_email"] = email
            return _reply(EMAIL_SAVED_REPLY.format(email=email, spelled=spell_email(email)))
        return _reply(VOICE_ONLY_REPLY)

    photo = photos[-1].inline_data
    result = await read_photo(photo.data, photo.mime_type)
    if result["status"] != "success":
        # Not saved: a blurry retake must not replace a good card read earlier.
        failures = callback_context.state.get("ecard_failures", 0) + 1
        callback_context.state["ecard_failures"] = failures
        reply = result["ask_caller"]
        if failures >= ECARD_FAILURES_FOR_HANDOFF:
            reply += (
                " If the photo keeps failing, you can read the details to Buddy on the "
                "call, or ask Buddy for a callback from a claims officer."
            )
        return _reply(reply)
    await callback_context.save_artifact(
        ECARD_ARTIFACT, types.Part(inline_data=types.Blob(data=photo.data, mime_type=photo.mime_type))
    )
    save_card_to_state(callback_context.state, result)
    return _reply(_card_summary(result))


async def _read_pdf(callback_context: CallbackContext, pdf: types.Blob) -> str:
    """Reads the family's PDF into this conversation's documents; the chat reply."""
    result = await read_family_pdf(callback_context.session.id, pdf.data, pdf.display_name)
    if result.get("status") != "success":
        return f"Sorry, I could not read that PDF ({result.get('error_message')}). You can try again, or ask on the call."
    names = callback_context.state.get(DOCS_STATE) or []
    if result["file_name"] not in names:
        callback_context.state[DOCS_STATE] = [*names, result["file_name"]]
    return (
        f"I have read your document \"{result['file_name']}\" ({result['pages']} pages). "
        "On the call, ask me about it, for example: what does my policy schedule say about room rent?"
    )


def require_spoken_yes(tool: BaseTool, args: dict, tool_context: ToolContext) -> dict | None:
    """before_tool_callback: blocks a write tool until the caller said yes.

    ADK runs this before every tool call, also during a live call. For a
    write tool it checks that:
      1. its details were prepared (prepare_claim / prepare_preauth) and
         so read back;
      2. at least MIN_READBACK_SECONDS have passed since, so the model did
         not prepare and save in the same breath without asking;
      3. the caller's words, passed in `caller_confirmation`, are a clear yes.

    Returns:
        None to let the tool run, or an error dict that the model gets
        instead of the tool's result (the tool does not run).
    """
    if tool.name in SLOW_TOOLS:
        return _one_lookup_at_a_time(tool.name, tool_context.state)
    if tool.name not in WRITE_TOOLS:
        return None
    state_key, prepare_tool, question = WRITE_TOOLS[tool.name]
    pending = tool_context.state.get(state_key)
    if not pending:
        return {
            "status": "error",
            "error_message": f"Blocked: nothing was prepared and read back. Call {prepare_tool} first.",
        }
    if time.time() - pending.get("prepared_at", 0) < MIN_READBACK_SECONDS:
        return {
            "status": "error",
            "error_message": "Blocked: read the details back to the caller and wait for their answer first.",
        }
    if not caller_said_yes(args.get("caller_confirmation", "")):
        return {
            "status": "error",
            "error_message": (
                f"Blocked: the caller has not clearly said yes. Ask once more, simply: "
                f"{question} If they say no, do not save it."
            ),
        }
    return None


def _handoff_reason(tool_name: str, response, state) -> str | None:
    """Which hand-off trigger, if any, this tool result fires."""
    if tool_name == "policy_expert":
        text = response.get("result", "") if isinstance(response, dict) else str(response or "")
        if NOT_COVERED_MARK.casefold() in text.casefold():
            return "denial_risk"
        if "source:" not in text.casefold():  # the wording did not answer
            return "not_in_wording"
        return None

    if not isinstance(response, dict):
        return None
    if response.get("status") != "error":
        state["tool_errors_in_a_row"] = 0
        return None
    if str(response.get("error_message", "")).startswith("Blocked"):
        return None  # the spoken-yes guard did its job: not a failure

    errors = state.get("tool_errors_in_a_row", 0) + 1
    state["tool_errors_in_a_row"] = errors
    if tool_name == "read_ecard" and "attached" not in response.get("error_message", ""):
        failures = state.get("ecard_failures", 0) + 1  # blurry or unreadable photo
        state["ecard_failures"] = failures
        if failures >= ECARD_FAILURES_FOR_HANDOFF:
            return "unclear_ecard"
    if tool_name == "read_ecard" and state.get("ecard_failures", 0) >= ECARD_FAILURES_FOR_HANDOFF:
        return "unclear_ecard"  # photos already failed in the chat
    if errors >= TOOL_ERRORS_FOR_HANDOFF:
        return "tool_errors"
    return None


def _one_lookup_at_a_time(tool_name: str, state) -> dict | None:
    """Lets a slow tool run only if no call to it is already running."""
    key = f"{tool_name}_started_at"
    started = state.get(key)
    if started and time.time() - started < SLOW_TOOL_TIMEOUT_SECONDS:
        return {
            "status": STILL_CHECKING,
            "message": (
                "Still checking: the caller's earlier question is being looked up in the policy "
                "wording right now. Tell the caller briefly that you are still checking and the "
                "answer is coming. Do not call this tool again for it."
            ),
        }
    state[key] = time.time()
    return None


def watch_for_handoff(tool: BaseTool, args: dict, tool_context: ToolContext, tool_response) -> dict | None:
    """after_tool_callback: suggests a human hand-off when a tool result calls for one.

    Triggers (the reason names match request_human_callback):
      - unclear_ecard: the e-card photo was refused or unreadable twice;
      - tool_errors: three tool errors in a row;
      - denial_risk: the Policy Expert says the treatment is not covered;
      - not_in_wording: the Policy Expert found no answer (no "Source:" line).
    Asking for a person and distress are heard by the voice model itself,
    which calls request_human_callback directly.

    Returns:
        None to keep the result as it is, or the result with
        "handoff_suggested" (the reason) and a note for the model.
    """
    if tool.name == "request_human_callback":
        return None
    state = tool_context.state
    if tool.name in SLOW_TOOLS:
        if isinstance(tool_response, dict) and tool_response.get("status") == STILL_CHECKING:
            return None  # a repeat while the first lookup runs: not an answer
        state[f"{tool.name}_started_at"] = None  # the lookup is done
    reason = _handoff_reason(tool.name, tool_response, state)
    if reason is None:
        return None
    state["handoff_triggers"] = list(state.get("handoff_triggers") or []) + [reason]
    hint = {
        "handoff_suggested": reason,
        "handoff_note": (
            "First tell the caller the answer above. Then offer a callback from a "
            f"claims officer; if they agree, call request_human_callback with reason '{reason}'."
        ),
    }
    if isinstance(tool_response, dict):
        return tool_response | hint
    return {"result": tool_response} | hint
