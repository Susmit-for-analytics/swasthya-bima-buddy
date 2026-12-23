"""ADK eval of Buddy's behaviour: a text twin of the voice agent (see agent.py).

Run from the project root:
    adk eval evals/voice_twin evals/voice_twin/voice_cases.test.json ^
        --config_file_path evals/voice_twin/test_config.json --print_detailed_results
"""

import os
import sys
from pathlib import Path

# adk eval puts evals/ on sys.path, not the project root where bima_buddy lives.
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# The judge (Gemini 4 Carbon) is created by ADK from its model name, so it reads
# these: every model through Gemini Enterprise Agent Platform, never an API key.
os.environ.setdefault("GOOGLE_GENAI_USE_ENTERPRISE", "TRUE")
os.environ.setdefault("GOOGLE_CLOUD_LOCATION", "global")
if "GOOGLE_CLOUD_PROJECT" not in os.environ:
    import google.auth

    try:
        os.environ["GOOGLE_CLOUD_PROJECT"] = google.auth.default()[1] or ""
    except google.auth.exceptions.DefaultCredentialsError:
        pass  # unit tests without credentials: no model is called

from . import agent  # noqa: E402
