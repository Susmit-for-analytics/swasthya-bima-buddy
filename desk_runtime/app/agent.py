"""The app Agent Runtime serves: the Claims Desk agent (claims_desk/agent.py).

agents-cli's server (fast_api_app.py) expects an `app` package exposing an
ADK App named "app"; this file only points it at our agent.
"""

from google.adk.apps import App

from claims_desk.agent import root_agent

app = App(name="app", root_agent=root_agent)
