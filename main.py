"""FastAPI entry point for the container (Docker locally, Cloud Run in the cloud).

ADK's get_fast_api_app() serves the same dev UI as `adk web`, including the
/run_live WebSocket behind the call (phone) button. Every folder next to this
file is treated as an agent; in the container that is only bima_buddy/.

Environment variables (all optional):
    PORT              port to listen on; Cloud Run sets it (default 8080)
    SESSION_DB_URL    session database URL; in memory until the Cloud SQL step
    TRACE_TO_CLOUD    "true" to send traces to Cloud Trace (needs GOOGLE_CLOUD_PROJECT)
    AGENTS_DIR        folder that holds the agent packages (default: this folder)

Run in the container:
    uvicorn main:app --host 0.0.0.0 --port 8080
"""

import os
from pathlib import Path

from google.adk.cli.fast_api import get_fast_api_app

AGENTS_DIR = os.getenv("AGENTS_DIR", str(Path(__file__).resolve().parent))

app = get_fast_api_app(
    agents_dir=AGENTS_DIR,
    session_service_uri=os.getenv("SESSION_DB_URL", "memory://"),
    artifact_service_uri="memory://",
    web=True,
    trace_to_cloud=os.getenv("TRACE_TO_CLOUD", "false").lower() == "true",
)
