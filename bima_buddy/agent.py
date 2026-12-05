"""Swasthya-Bima Buddy voice agent: Live voice + estimator + Policy Expert.

An ordinary LlmAgent on a Live API model. The adk web call (phone) button
opens the /run_live WebSocket, so this agent already supports barge-in:
when the caller talks over it, the Live API stops the reply and ADK yields an
event with `interrupted=True`.

The model is Gemini 3.8 Live on Agent Platform, configured in models.py with
its own regional client (Live models are served from us-central1, not global).

Tools:
    estimate_out_of_pocket   deterministic money maths (tools/estimator.py)
    policy_expert            text agent that searches the policy wordings
                             (policy_expert.py), called through AgentTool

Run from the project root:
    adk web --no-reload
then select `bima_buddy` and click the call (phone) button.
"""

from google.adk.agents import LlmAgent
from google.adk.tools import AgentTool

from .models import live_model
from .policy_expert import policy_expert
from .prompts import VOICE_INSTRUCTION
from .tools import estimate_out_of_pocket

root_agent = LlmAgent(
    name="bima_buddy",
    model=live_model(),
    description=(
        "Voice assistant that helps families understand a health-insurance "
        "policy and claim, in Hindi, Bengali and English."
    ),
    instruction=VOICE_INSTRUCTION,
    tools=[estimate_out_of_pocket, AgentTool(agent=policy_expert)],
)
