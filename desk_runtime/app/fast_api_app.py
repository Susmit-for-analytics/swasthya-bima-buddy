"""The Claims Desk server on Agent Runtime (from the agents-cli ADK template).

One FastAPI app with three surfaces, all for the same Claims Desk agent:
  - the ADK routes (/run_sse, /apps/...) and the adk web UI;
  - A2A under /a2a/app (JSON-RPC and the agent card), so other agents can
    call the desk over the A2A protocol;
  - the reasoning_engine routes (/api/reasoning_engine, ...), which the
    Console playground and Gemini Enterprise call.
Agent Runtime builds the container (../Dockerfile) and exposes these under
https://{location}-aiplatform.googleapis.com/reasoningEngines/v1/{resource}/api/...

Run locally from desk_runtime/ (after scripts/deploy_desk.py --stage-only):
    uvicorn app.fast_api_app:app --port 8000
"""

import contextlib
import os
from collections.abc import AsyncIterator

from a2a.server.tasks import InMemoryTaskStore
from fastapi import FastAPI
from google.adk.cli.fast_api import get_fast_api_app
from google.adk.runners import Runner

from app.app_utils import services
from app.app_utils.a2a import attach_a2a_routes
from app.app_utils.reasoning_engine_adapter import attach_reasoning_engine_routes

otel_to_cloud = os.environ.get("GOOGLE_CLOUD_AGENT_ENGINE_ENABLE_TELEMETRY", "").lower() in ("true", "1")

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    from app.agent import app as adk_app
    from app.agent import root_agent

    runner = Runner(
        app=adk_app,
        session_service=services.get_session_service(),
        artifact_service=services.get_artifact_service(),
        auto_create_session=True,
    )
    app.state.runner = runner
    app.state.agent_app_name = adk_app.name
    await attach_a2a_routes(
        app,
        agent=root_agent,
        runner=runner,
        task_store=InMemoryTaskStore(),
        rpc_path=f"/a2a/{adk_app.name}",
    )
    yield


app: FastAPI = get_fast_api_app(
    agents_dir=AGENT_DIR,
    web=True,
    artifact_service_uri=services.ARTIFACT_SERVICE_URI,
    session_service_uri=services.SESSION_SERVICE_URI,
    otel_to_cloud=otel_to_cloud,
    lifespan=lifespan,
)
app.title = "Bima Claims Desk"
app.description = "Claims desk agent for hospital insurance-desk staff (Swasthya-Bima Buddy)"

# Routes the Console playground and Gemini Enterprise (ADK registration) call.
attach_reasoning_engine_routes(app)
