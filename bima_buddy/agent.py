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

Callback:
    handle_chat_upload       answers chat messages: an e-card photo attached
                             with the paperclip is read and saved (callbacks.py)

Run from the project root:
    adk web --no-reload
then select `bima_buddy` and click the call (phone) button.
"""

from google.adk.agents import LlmAgent
from google.adk.tools import AgentTool

from .callbacks import handle_chat_upload
from .models import live_model
from .policy_expert import policy_expert
from .prompts import VOICE_INSTRUCTION
from .tools import confirm_ecard_field, estimate_out_of_pocket, read_ecard

root_agent = LlmAgent(
    name="bima_buddy",
    model=live_model(),
    description=(
        "Voice assistant that helps families understand a health-insurance "
        "policy and claim, in Hindi, Bengali and English."
    ),
    instruction=VOICE_INSTRUCTION,
    tools=[
        read_ecard,
        confirm_ecard_field,
        estimate_out_of_pocket,
        AgentTool(agent=policy_expert),
    ],
    # Chat messages (the e-card photo attached with the paperclip) are
    # answered here, because the Live model only takes calls.
    before_agent_callback=handle_chat_upload,
)
