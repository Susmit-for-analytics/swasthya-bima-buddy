"""A2UI cards for the Claims Desk in Gemini Enterprise: a pre-auth card with buttons.

When the desk is registered in Gemini Enterprise over A2A (Cloud Run service
bima-desk-a2a, /a2a/app), Gemini Enterprise can draw A2UI cards: real buttons
and input boxes instead of text. This file builds them IN CODE from the
database rows (the model never writes UI JSON) and handles the button clicks.

  preauth_card(draft)    one pre-auth draft (an item of preauth_drafts()) as
                         A2UI v0.9 messages: createSurface, updateComponents,
                         updateDataModel. A draft gets two boxes (officer
                         name, note for the family) and two buttons: Approve
                         (submit to the TPA) and Return to family.
  with_a2ui_cards(part)  the desk's A2A part converter: a tool result that
                         carries "a2ui" goes out as A2UI data parts (MIME
                         application/json+a2ui), everything else as usual.
  on_card_action(ctx)    before_agent_callback: a button click comes back as
                         {"version": "v0.9", "action": {...}}; it runs the same
                         review_preauth code as a typed request, without the
                         model, and answers in one line.

The A2UI version and catalog are the ones Gemini Enterprise documents
(v0.9, its composite catalog). Over ADK registration (Agent Runtime) nothing
here is used: the model reads the same tool result as text.
"""

import json
import uuid

from google.adk.agents.callback_context import CallbackContext
from google.genai import types

A2UI_VERSION = "v0.9"
A2UI_EXTENSION_URI = "https://a2ui.org/a2a-extension/a2ui/v0.9"
CATALOG_ID = "https://www.gstatic.com/vertexaisearch/a2ui/v0_9/gemini_enterprise_composite_catalog.json"
A2UI_MIME_TYPE = "application/json+a2ui"  # the v0.9 MIME type
MAX_CARDS = 5

# Button name -> review_preauth action.
CARD_ACTIONS = {"approve_preauth": "approve", "return_preauth": "return"}


def a2ui_extension():
    """The agent-card entry that tells Gemini Enterprise the desk can send A2UI v0.9."""
    # a2a-sdk is installed in the desk container (desk_runtime/requirements.txt),
    # not with the voice app, so the A2A imports are here, not at the top.
    from a2a.types import AgentExtension

    return AgentExtension(
        uri=A2UI_EXTENSION_URI,
        description="Ability to render A2UI v0.9",
        required=False,
        params={"supportedCatalogIds": [CATALOG_ID]},
    )


def _text(cid: str, text: str, variant: str = "body") -> dict:
    return {"id": cid, "component": "Text", "text": text, "variant": variant}


def _button(cid: str, label: str, name: str, draft: str, primary: bool) -> list[dict]:
    """A button (and its label): sends `name` with the draft and the two boxes' values."""
    return [
        _text(f"{cid}_label", label),
        {
            "id": cid,
            "component": "Button",
            "child": f"{cid}_label",
            "variant": "primary" if primary else "default",
            "action": {
                "event": {
                    "name": name,
                    "context": {"draft": draft, "officer": {"path": "/officer"}, "note": {"path": "/note"}},
                }
            },
        },
    ]


def preauth_card(d: dict) -> list[dict]:
    """One pre-auth draft as A2UI v0.9 messages (a new surface each time)."""
    surface = f"preauth-{d['draft']}-{uuid.uuid4().hex[:6]}"
    waiting = d["status"] == "draft"
    shown = {k: "-" if v in (None, "") else v for k, v in d.items()}  # an empty field shows "-"
    lines = [
        f"**Patient:** {shown['patient']}  ·  **Hospital:** {shown['hospital']}",
        f"**Insurer / plan:** {shown['insurer']}, {shown['plan']}  ·  **Sum insured:** {shown['sum_insured']}",
        f"**Admission:** {shown['admission_date']}  ·  **Diagnosis:** {shown['diagnosis']}  ·  **Treatment:** {shown['treatment']}",
        f"**Doctor:** {shown['treating_doctor']}  ·  **Room:** {shown['room']}  ·  **Expected days:** {shown['expected_days']}",
        f"**Hospital estimate:** {shown['hospital_estimate']}  ·  **Family share (estimate):** {shown['family_share_estimate']}",
        f"**Family said:** \"{shown['family_said']}\"  ·  **Prepared:** {shown['prepared_at']}",
    ]
    status = {"draft": "waiting for the desk", "submitted": "submitted to the TPA", "returned": "returned to the family"}
    components = [
        {"id": "root", "component": "Card", "child": "body"},
        _text("title", f"Pre-auth {d['draft']}: {status.get(d['status'], d['status'])}", "h3"),
        *[_text(f"line{i}", line) for i, line in enumerate(lines)],
        {"id": "rule", "component": "Divider"},
    ]
    children = ["title", *[f"line{i}" for i in range(len(lines))], "rule"]
    if waiting:
        components += [
            {"id": "officer", "component": "TextField", "label": "Your name (officer)", "value": {"path": "/officer"}},
            {"id": "note", "component": "TextField", "label": "Note for the family (needed to return)",
             "value": {"path": "/note"}, "variant": "longText"},
            *_button("approve", "Approve: submit to TPA", "approve_preauth", d["draft"], primary=True),
            *_button("return", "Return to family", "return_preauth", d["draft"], primary=False),
            {"id": "buttons", "component": "Row", "children": ["approve", "return"]},
        ]
        children += ["officer", "note", "buttons"]
    else:
        decision = f"**Decision by:** {d['reviewed_by'] or '-'}"
        if d.get("review_note"):
            decision += f"  ·  **Note:** {d['review_note']}"
        components.append(_text("decision", decision))
        children.append("decision")
    components.append({"id": "body", "component": "Column", "children": children})

    messages = [
        {"version": A2UI_VERSION, "createSurface": {"surfaceId": surface, "catalogId": CATALOG_ID}},
        {"version": A2UI_VERSION, "updateComponents": {"surfaceId": surface, "components": components}},
    ]
    if waiting:
        messages.append(
            {"version": A2UI_VERSION, "updateDataModel": {"surfaceId": surface, "path": "/", "value": {"officer": "", "note": ""}}}
        )
    return messages


def preauth_cards(drafts: list[dict]) -> list[dict]:
    """The A2UI messages for the first MAX_CARDS drafts."""
    return [message for d in drafts[:MAX_CARDS] for message in preauth_card(d)]


def with_a2ui_cards(part: types.Part):
    """A2A part converter: a tool result with "a2ui" becomes A2UI data parts."""
    from google.adk.a2a import _compat
    from google.adk.a2a.converters.part_converter import convert_genai_part_to_a2a_part

    response = part.function_response.response if part.function_response else None
    if isinstance(response, dict) and response.get("a2ui"):
        return [
            _compat.make_data_part(data=message, metadata={"mimeType": A2UI_MIME_TYPE})
            for message in response["a2ui"]
        ]
    return convert_genai_part_to_a2a_part(part)


def card_action(content: types.Content | None) -> dict | None:
    """The A2UI action in a message (a button click), or None.

    ADK hands an A2A data part to the agent as a text blob wrapped in
    <a2a_datapart_json> tags; a text part is read the same way.
    """
    for part in (content.parts or []) if content else []:
        raw = part.text or (part.inline_data.data.decode("utf-8", "ignore") if part.inline_data and part.inline_data.data else "")
        start, end = raw.find("{"), raw.rfind("}")
        if start == -1 or end <= start:
            continue
        try:
            message = json.loads(raw[start : end + 1])
        except ValueError:
            continue
        if isinstance(message, dict) and isinstance(message.get("action"), dict):
            return message["action"]
    return None


async def on_card_action(callback_context: CallbackContext) -> types.Content | None:
    """before_agent_callback: runs a pre-auth button click without the model."""
    from .tools import review_preauth  # tools.py imports this file

    action = card_action(callback_context.user_content)
    if not action or action.get("name") not in CARD_ACTIONS:
        return None
    context = action.get("context") or {}
    draft = str(context.get("draft") or "")
    result = await review_preauth(
        draft, CARD_ACTIONS[action["name"]], str(context.get("officer") or ""), str(context.get("note") or "")
    )
    if result.get("status") != "success":
        reply = f"{draft} not changed: {result.get('error_message')}"
    elif result["to"] == "submitted":
        reply = f"{draft} approved by {context['officer']}: submitted to the TPA / insurer."
    else:
        reply = (f"{draft} returned to the family by {context['officer']}. "
                 f"They will hear the note when they ask Buddy: \"{context['note']}\".")
    return types.Content(role="model", parts=[types.Part(text=reply)])
