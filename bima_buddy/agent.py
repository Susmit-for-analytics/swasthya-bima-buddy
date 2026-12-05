# Author: Susmit Banerjee
# Date: 2026-12-04

"""Swasthya-Bima Buddy voice agent, step 1: Live voice + estimator tool.

An ordinary LlmAgent on a Live API model. The adk web call (phone) button
opens the /run_live WebSocket, so this agent already supports barge-in:
when the caller talks over it, the Live API stops the reply and ADK yields an
event with `interrupted=True`.

The model is Gemini 3.8 Live on Agent Platform, configured in models.py with
its own regional client (Live models are served from us-central1, not global).

Run from the project root:
    adk web
then select `bima_buddy` and click the call (phone) button.
"""

from google.adk.agents import LlmAgent

from .models import live_model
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
    tools=[estimate_out_of_pocket],
)
