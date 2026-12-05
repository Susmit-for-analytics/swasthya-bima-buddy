"""FastAPI entry point for the container (Docker locally, Cloud Run in the cloud).

ADK's get_fast_api_app() serves the same dev UI as `adk web`, including the
/run_live WebSocket behind the call (phone) button. Every folder next to this
file is treated as an agent; in the container that is only bima_buddy/.

Environment variables (all optional):
    PORT              port to listen on; Cloud Run sets it (default 8080)
    SESSION_DB_URL    session database URL; in memory until the Cloud SQL step
    TRACE_TO_CLOUD    "true" to send traces to Cloud Trace (needs GOOGLE_CLOUD_PROJECT)

Run in the container:
    uvicorn main:app --host 0.0.0.0 --port 8080
"""

import os

from google.adk.cli.fast_api import get_fast_api_app

# The folder this file is in (/app in the container). It holds bima_buddy/.
AGENTS_DIR = os.path.dirname(os.path.abspath(__file__))

# Browser origins ADK accepts besides the service's own URL. Through
# `gcloud run services proxy` the page runs at http://localhost:8080 while
# Cloud Run sees its run.app host; without this, ADK's origin check answers
# 403 to the dev UI's scripts and to the voice WebSocket.
ALLOW_ORIGINS = ["http://localhost:8080"]

app = get_fast_api_app(
    agents_dir=AGENTS_DIR,
    allow_origins=ALLOW_ORIGINS,
    session_service_uri=os.getenv("SESSION_DB_URL", "memory://"),
    artifact_service_uri="memory://",
    web=True,
    trace_to_cloud=os.getenv("TRACE_TO_CLOUD", "false").lower() == "true",
)
