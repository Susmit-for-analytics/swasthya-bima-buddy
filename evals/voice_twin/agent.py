"""Buddy's text twin for ADK evaluation.

The voice agent runs on Gemini 3.8 Live, which only takes audio, so `adk eval`
cannot send it text. The twin is the same agent in every other way: the same
prompt (voice_instruction), the same tools, the same spoken-yes gate and
hand-off triggers, on Gemini 4 Hydrogen. What the eval measures is Buddy's
behaviour: which tool it calls, in which language it answers, whether it waits
for a clear yes, refuses medical advice, never promises approval.

Reads are real (Agent Search through policy_expert, the estimator, the
family-document search). Writes are mocked by `sandbox_writes`: a claim,
pre-auth draft, email or callback in an eval never reaches Cloud SQL or Gmail.
The mock runs AFTER the spoken-yes gate, so the gate is tested too.

No chat-upload callback: in the voice app it answers every typed message with
"please call", which would hide the agent from the eval. The e-card is put in
the session state by the eval case instead.
"""

from google.adk.agents import LlmAgent
from google.adk.tools import BaseTool, ToolContext

from bima_buddy.agent import root_agent as voice_agent
from bima_buddy.agent import voice_instruction
from bima_buddy.callbacks import require_spoken_yes, watch_for_handoff
from bima_buddy.models import reasoning_model

TEXT_NOTE = (
    "\nThis conversation is typed, not spoken: the caller's words arrive as text. "
    "Behave exactly as on a call.\n"
)

# What each write tool returns in an eval, shaped like the real result.
MOCK_RESULTS = {
    "intimate_claim": {
        "status": "success", "claim_ref": "CLM-9001", "already_registered": False,
        "say": "Tell the caller the claim number slowly, and that the insurer will review it; never promise approval.",
    },
    "save_preauth_draft": {
        "status": "success", "preauth_ref": "PA-9001", "already_saved": False,
        "say": "Tell the caller the number slowly, that the hospital insurance desk will check it "
               "and send it to the TPA, and that the insurer decides; never promise approval.",
    },
    "send_checklist_email": {
        "status": "success", "sent_to": "family@example.com", "already_sent": False,
        "say": "Tell them it is sent and to check the spam folder if it is not in the inbox.",
    },
    "request_human_callback": {
        "status": "success", "ticket": "HO-9001", "priority": "high", "already_requested": False,
        "phone_read_back": "9 8 7 6 5 4 3 2 1 0",
        "say": "Tell the caller a claims officer will call them back soon, and the ticket number slowly. "
               "Do not promise a time or an outcome. Then read phone_read_back digit by digit and ask if it is right.",
    },
    "check_case_status": {
        "status": "success", "found": False,
        "say": "Nothing is recorded for this conversation yet.",
    },
}


def sandbox_writes(tool: BaseTool, args: dict, tool_context: ToolContext) -> dict | None:
    """before_tool_callback: a write tool returns its mock instead of running."""
    if tool.name in MOCK_RESULTS:
        return MOCK_RESULTS[tool.name]
    return None


def twin_instruction(context) -> str:
    """The voice prompt, plus what the chat history would show on the app.

    On the app the family attaches the e-card in the chat first, and Buddy's
    reply ("I have read your card: ...") is in the conversation the Live model
    sees. An eval case puts the card in the session state instead, so it is
    told here in the same words.
    """
    card = context.state.get("ecard")
    seen = ""
    if card:
        seen = (
            "\nEarlier in this conversation the family attached their e-card in the chat and you read it: "
            f"{card.get('insurer')}, {card.get('plan_name')}, policy number {card.get('policy_number')}, "
            f"member {card.get('member_name')}, sum insured {card.get('sum_insured')}.\n"
        )
    return voice_instruction(context) + TEXT_NOTE + seen


root_agent = LlmAgent(
    name="bima_buddy",
    model=reasoning_model(),
    description=voice_agent.description,
    instruction=twin_instruction,
    tools=list(voice_agent.tools),
    # The gate first: if it blocks, the mock never runs.
    before_tool_callback=[require_spoken_yes, sandbox_writes],
    after_tool_callback=watch_for_handoff,
)
