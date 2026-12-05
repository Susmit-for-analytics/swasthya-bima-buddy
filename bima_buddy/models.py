# Author: Susmit Banerjee
# Date: 2026-12-04

"""One place for every model the project uses, all served by Agent Platform.

Each model gets its own google-genai client through `client_kwargs`, so the
Live model and the text models run from different locations in the same
process:

    gemini-3.8-live     voice-to-voice; Live models are regional (us-central1)
    gemini-4-hydrogen   supervisor, router and specialist agents (global)
    gemini-3.8-flash    e-card image extraction (global)
    gemini-4-carbon     LLM judge for evaluation runs only (global)

`enterprise=True` pins every call to Agent Platform (formerly Vertex AI),
never the Gemini API. Model IDs and locations come from config.py.
"""

from google.adk.models import Gemini

from .config import get_settings


def _agent_platform(location: str) -> dict:
    kwargs = {"enterprise": True, "location": location}
    project = get_settings().project
    if project:
        kwargs["project"] = project
    return kwargs


def live_model() -> Gemini:
    """Gemini 3.8 Live on Agent Platform, for the voice agent."""
    s = get_settings()
    return Gemini(model=s.live_model, client_kwargs=_agent_platform(s.live_location))


def reasoning_model() -> Gemini:
    """Gemini 4 Hydrogen on Agent Platform, for supervisor and specialists."""
    s = get_settings()
    return Gemini(model=s.reasoning_model, client_kwargs=_agent_platform(s.text_location))


def vision_model() -> Gemini:
    """Gemini 3.8 Flash on Agent Platform, for reading e-card photos."""
    s = get_settings()
    return Gemini(model=s.vision_model, client_kwargs=_agent_platform(s.text_location))
