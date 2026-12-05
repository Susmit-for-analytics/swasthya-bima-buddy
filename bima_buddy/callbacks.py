"""Lets the family attach the e-card photo in the adk web chat.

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

from google.adk.agents.callback_context import CallbackContext
from google.genai import types

from .tools.ecard import ECARD_ARTIFACT, read_photo, save_card_to_state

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
