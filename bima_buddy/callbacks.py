"""Callbacks of the voice agent.

handle_chat_upload (before_agent_callback): lets the family attach the e-card
photo in the adk web chat.

require_spoken_yes (before_tool_callback): write tools (intimate_claim) run
only after the claim was read back and the caller clearly said yes.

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
  - text only: reply that Buddy is a voice assistant (use the call button).

During a call (run_live) there is no chat message, so the callback returns
None and the voice agent runs as usual.
"""

import time

from google.adk.agents.callback_context import CallbackContext
from google.adk.tools import BaseTool, ToolContext
from google.genai import types

from .tools.claims import MIN_READBACK_SECONDS, caller_said_yes
from .tools.ecard import ECARD_ARTIFACT, read_photo, save_card_to_state

# Tools that change something outside the conversation (a database row now;
# email and hand-off later). They need a read-back and a spoken yes first.
WRITE_TOOLS = {"intimate_claim"}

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


def _reply(text: str) -> types.Content:
    return types.Content(role="model", parts=[types.Part(text=text)])


def _card_summary(result: dict) -> str:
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

    photos = [
        p for p in message.parts
        if p.inline_data and (p.inline_data.mime_type or "").startswith("image/")
    ]
    if not photos:
        return _reply(VOICE_ONLY_REPLY)

    photo = photos[-1].inline_data
    result = await read_photo(photo.data, photo.mime_type)
    if result["status"] != "success":
        # Not saved: a blurry retake must not replace a good card read earlier.
        return _reply(result["ask_caller"])
    await callback_context.save_artifact(
        ECARD_ARTIFACT, types.Part(inline_data=types.Blob(data=photo.data, mime_type=photo.mime_type))
    )
    save_card_to_state(callback_context.state, result)
    return _reply(_card_summary(result))


def require_spoken_yes(tool: BaseTool, args: dict, tool_context: ToolContext) -> dict | None:
    """before_tool_callback: blocks a write tool until the caller said yes.

    ADK runs this before every tool call, also during a live call. For a
    write tool it checks that:
      1. a claim was prepared (prepare_claim) and so read back;
      2. at least MIN_READBACK_SECONDS have passed since, so the model did
         not prepare and save in the same breath without asking;
      3. the caller's words, passed in `caller_confirmation`, are a clear yes.

    Returns:
        None to let the tool run, or an error dict that the model gets
        instead of the tool's result (the tool does not run).
    """
    if tool.name not in WRITE_TOOLS:
        return None
    pending = tool_context.state.get("pending_claim")
    if not pending:
        return {
            "status": "error",
            "error_message": "Blocked: no claim was prepared and read back. Call prepare_claim first.",
        }
    if time.time() - pending.get("prepared_at", 0) < MIN_READBACK_SECONDS:
        return {
            "status": "error",
            "error_message": "Blocked: read the claim back to the caller and wait for their answer first.",
        }
    if not caller_said_yes(args.get("caller_confirmation", "")):
        return {
            "status": "error",
            "error_message": (
                "Blocked: the caller has not clearly said yes. Ask once more, simply: "
                "shall I inform the insurer now, yes or no? If they say no, do not save it."
            ),
        }
    return None
