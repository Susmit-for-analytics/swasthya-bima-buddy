"""The app Agent Runtime serves: the Claims Desk agent (claims_desk/agent.py).

agents-cli's server (fast_api_app.py) expects an `app` package exposing an
ADK App named "app"; this file points it at our agent and adds Model Armor,
which screens the staff member's message, the desk's reply and every tool
result (bima_buddy/guardrails.py).
"""

from google.adk.apps import App

from bima_buddy.guardrails import desk_guard
from claims_desk.agent import root_agent

app = App(name="app", root_agent=root_agent, plugins=desk_guard())
