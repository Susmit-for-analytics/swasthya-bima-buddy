"""FastAPI entry point for the container (Docker locally, Cloud Run in the cloud).

ADK's get_fast_api_app() serves the same dev UI as `adk web`, including the
/run_live WebSocket behind the call (phone) button. Every folder next to this
file is treated as an agent; in the container that is only bima_buddy/.

Environment variables (all optional):
    PORT              port to listen on; Cloud Run sets it (default 8080)
    SESSION_DB_URL    where conversations are saved: "cloudsql://" = Cloud SQL
                      (bima_buddy/sessions.py; deploy.sh sets it), default
                      "memory://" (lost on restart; fine for a local run)
    TRACE_TO_CLOUD    "true" to send traces to Cloud Trace (needs GOOGLE_CLOUD_PROJECT)

Run in the container:
    uvicorn main:app --host 0.0.0.0 --port 8080
"""

import json
import os
import re

from google.adk.cli.fast_api import get_fast_api_app

from bima_buddy import sessions

# The folder this file is in (/app in the container). It holds bima_buddy/.
AGENTS_DIR = os.path.dirname(os.path.abspath(__file__))

# Browser origins ADK accepts besides the service's own URL. Through
# `gcloud run services proxy` the page runs at http://localhost:8080 while
# Cloud Run sees its run.app host; without this, ADK's origin check answers
# 403 to the dev UI's scripts and to the voice WebSocket.
ALLOW_ORIGINS = ["http://localhost:8080"]

class ExplicitVadSignal:
    """Asks Gemini Live for speech start/end signals on every voice call.

    The dev UI opens /run_live without `explicit_vad_signal`; this adds it, so
    the voice trace (bima_buddy/voice_trace.py) gets the exact moment the
    caller starts and stops speaking. It only adds signals: Gemini Live's
    turn-taking and barge-in behave the same.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        """Answers the dev UI's session-list request with an empty list; passes everything else on."""
        query = scope.get("query_string", b"")
        if scope["type"] == "websocket" and scope["path"].endswith("/run_live") and b"explicit_vad_signal" not in query:
            scope = dict(scope, query_string=query + (b"&" if query else b"") + b"explicit_vad_signal=true")
        await self.app(scope, receive, send)


class HideSessionList:
    """Answers the dev UI's "list my sessions" with an empty list.

    The dev UI calls every visitor "user", so on a public link that list would
    show every family's saved conversations to anyone. Each conversation can
    still be opened by its own session ID (a random UUID, in the family's own
    browser address bar), and creating, reading and saving sessions work as
    before.
    """

    LIST = re.compile(r"^/apps/[^/]+/users/[^/]+/sessions/?$")

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] == "GET" and self.LIST.match(scope["path"]):
            body = json.dumps([]).encode()
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-type", b"application/json"),
                                    (b"content-length", str(len(body)).encode())]})
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


sessions.register()  # session_service_uri "cloudsql://" -> Cloud SQL

app = get_fast_api_app(
    agents_dir=AGENTS_DIR,
    allow_origins=ALLOW_ORIGINS,
    session_service_uri=os.getenv("SESSION_DB_URL", "memory://"),
    artifact_service_uri="memory://",
    web=True,
    trace_to_cloud=os.getenv("TRACE_TO_CLOUD", "false").lower() == "true",
)
app.add_middleware(ExplicitVadSignal)
app.add_middleware(HideSessionList)
