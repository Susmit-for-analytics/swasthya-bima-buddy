"""Swasthya-Bima Buddy voice agent: Live voice + e-card + Policy Expert + estimator.

An ordinary LlmAgent on a Live API model. The adk web call (phone) button
opens the /run_live WebSocket, so this agent already supports barge-in:
when the caller talks over it, the Live API stops the reply and ADK yields an
event with `interrupted=True`.

The model is Gemini 3.8 Live on Agent Platform, configured in models.py with
its own regional client (Live models are served from us-central1, not global).

Tools:
    read_ecard               reads the uploaded e-card photo (tools/ecard.py)
    confirm_ecard_field      saves a field the caller confirmed or corrected
    estimate_out_of_pocket   deterministic money maths (tools/estimator.py)
    policy_expert            text agent that searches the policy wordings
                             (policy_expert.py), called through AgentTool
    ask_my_document          answers from the PDF the family attached: hybrid search
                             in Cloud SQL, then Gemini 3.8 Flash (tools/my_document.py)
    prepare_claim            checks the claim details and returns the read-back
    intimate_claim           saves the claim in Cloud SQL (tools/claims.py)
    prepare_preauth          fills the cashless pre-auth request, returns the read-back
    save_preauth_draft       saves it for the hospital insurance desk (tools/preauth.py)
    check_case_status        asks the Claims Desk over A2A what happened with this
                             conversation's callback, pre-auth and claim (tools/case_status.py)
    prepare_checklist_email  builds the document checklist email, returns the address to read back
    send_checklist_email     sends it from Buddy's Gmail (tools/checklist.py, gmail.py)
    request_human_callback   books a callback from a claims officer (tools/handoff.py)

Callbacks (callbacks.py):
    handle_chat_upload       answers chat messages: an e-card photo attached
                             with the paperclip is read and saved; a typed
                             email address is kept for the checklist
    require_spoken_yes       blocks intimate_claim, save_preauth_draft and
                             send_checklist_email until
                             the details were read back and the caller clearly
                             said yes
    watch_for_handoff        adds "handoff_suggested" to a tool result when a
                             person should take over

Run from the project root:
    adk web --no-reload
then select `bima_buddy` and click the call (phone) button.
"""

from google.adk.agents import LlmAgent
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.apps import App
from google.adk.tools import AgentTool

from .callbacks import handle_chat_upload, require_spoken_yes, watch_for_handoff
from .guardrails import voice_guard
from .models import live_model
from .policy_expert import policy_expert
from .prompts import VOICE_INSTRUCTION
from .tools import (
    ask_my_document,
    check_case_status,
    confirm_ecard_field,
    estimate_out_of_pocket,
    intimate_claim,
    prepare_checklist_email,
    prepare_claim,
    prepare_preauth,
    read_ecard,
    request_human_callback,
    save_preauth_draft,
    send_checklist_email,
)
from .tools.claims import today_in_india
from .voice_trace import VoiceTracePlugin

def voice_instruction(_context: ReadonlyContext) -> str:
    """The voice prompt plus today's date in India, so the model can turn
    "aaj" or "kal" into an admission date for prepare_claim."""
    today = today_in_india()
    return f"{VOICE_INSTRUCTION}\nToday's date in India is {today:%A, %d %B %Y} ({today.isoformat()}).\n"


root_agent = LlmAgent(
    name="bima_buddy",
    model=live_model(),
    description=(
        "Voice assistant that helps families understand a health-insurance "
        "policy and claim, in Hindi, Bengali and English."
    ),
    instruction=voice_instruction,
    tools=[
        read_ecard,
        confirm_ecard_field,
        estimate_out_of_pocket,
        AgentTool(agent=policy_expert),
        ask_my_document,
        prepare_claim,
        intimate_claim,
        prepare_preauth,
        save_preauth_draft,
        check_case_status,
        prepare_checklist_email,
        send_checklist_email,
        request_human_callback,
    ],
    # Chat messages (the e-card photo attached with the paperclip) are
    # answered here, because the Live model only takes calls.
    before_agent_callback=handle_chat_upload,
    # Write tools run only after a read-back and a clear spoken yes.
    before_tool_callback=require_spoken_yes,
    # Tool results that call for a person get "handoff_suggested".
    after_tool_callback=watch_for_handoff,
)

# The App wraps the agent with plugins; adk web and main.py serve `app` when it
# exists. VoiceTracePlugin logs turn timing (no words) for the barge-in test;
# Model Armor screens every tool result (guardrails.py).
app = App(name="bima_buddy", root_agent=root_agent, plugins=[VoiceTracePlugin(), *voice_guard()])
