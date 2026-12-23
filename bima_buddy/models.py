"""One place for every model the project uses, all served by Agent Platform.

Each model gets its own google-genai client through `client_kwargs`, so the
Live model and the text models run from different locations in the same
process:

    gemini-3.8-live     voice-to-voice; Live models are regional (us-central1)
    gemini-4-hydrogen   supervisor, router and specialist agents (global)
    gemini-3.8-flash    e-card image extraction; answers from the family's PDF (global)
    gemini-embedding-2  vectors for the answer cache and the family's PDF chunks (global)

The evaluation's judge (Gemini 4 Argon) is set in evals/voice_twin/test_config.json.

`enterprise=True` pins every call to Agent Platform (formerly Vertex AI),
never the Gemini API. Model IDs and locations come from config.py.

The Live model is a LiveGemini: before each call opens, it tells Gemini
Live's speech transcription the languages a call can be in (CALL_LANGUAGES).
adk web builds the call's RunConfig itself, with plain transcription, so
connect() is the one place our code can add these hints.
"""

import contextlib
from functools import lru_cache

from google import genai
from google.adk.models import Gemini, LlmRequest
from google.genai import types

from .config import get_settings


def _agent_platform(location: str) -> dict:
    """Client settings that send a model's calls to Agent Platform in the given location."""
    kwargs = {"enterprise": True, "location": location}
    project = get_settings().project
    if project:
        kwargs["project"] = project
    return kwargs


# BCP-47 codes of the languages a call can be in. Gemini Live's transcription
# detects the language by itself; these hints keep it to our three, so a
# Bengali caller is written in Bengali script (not in English letters) and a
# Hindi reply in Devanagari. Hinglish is Hindi with English words: it comes
# out in one script or the other, chosen by the transcription.
CALL_LANGUAGES = ["hi-IN", "bn-IN", "en-IN"]


def add_language_hints(config: types.LiveConnectConfig) -> None:
    """Sets CALL_LANGUAGES on the input (caller) and output (Buddy) transcription."""
    for name in ("input_audio_transcription", "output_audio_transcription"):
        transcription = getattr(config, name) or types.AudioTranscriptionConfig()
        transcription.language_codes = list(CALL_LANGUAGES)
        setattr(config, name, transcription)


class LiveGemini(Gemini):
    """Gemini Live with language hints for the call's transcription."""

    @contextlib.asynccontextmanager
    async def connect(self, llm_request: LlmRequest):
        add_language_hints(llm_request.live_connect_config)
        async with super().connect(llm_request) as connection:
            yield connection


def live_model() -> Gemini:
    """Gemini 3.8 Live on Agent Platform, for the voice agent."""
    s = get_settings()
    return LiveGemini(model=s.live_model, client_kwargs=_agent_platform(s.live_location))


def reasoning_model() -> Gemini:
    """Gemini 4 Hydrogen on Agent Platform, for supervisor and specialists."""
    s = get_settings()
    return Gemini(model=s.reasoning_model, client_kwargs=_agent_platform(s.text_location))


def vision_model() -> Gemini:
    """Gemini 3.8 Flash on Agent Platform, for reading e-card photos."""
    s = get_settings()
    return Gemini(model=s.vision_model, client_kwargs=_agent_platform(s.text_location))


@lru_cache
def embedding_client() -> genai.Client:
    """google-genai client on Agent Platform for embeddings (answer_cache.py)."""
    return genai.Client(**_agent_platform(get_settings().text_location))
