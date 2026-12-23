"""The Claims Desk server on Agent Runtime (from the agents-cli ADK template).

One FastAPI app with these surfaces:
  - the ADK routes (/run_sse, /apps/...) and the adk web UI;
  - A2A under /a2a/app (JSON-RPC and the agent card): the Claims Desk
    supervisor, for staff and for Gemini Enterprise's A2A registration;
  - A2A under /a2a/case_status: a read-only agent with no model that the
    family's voice agent asks for its own case (claims_desk/case_status.py);
    it never reaches the supervisor's staff tools;
  - the reasoning_engine routes (/api/reasoning_engine, ...), which the
    Console playground and Gemini Enterprise (ADK registration) call.

The same container runs in two places:
  - Agent Runtime (scripts/deploy_desk.py): Gemini Enterprise, ADK mode;
    sessions in Agent Runtime's managed Sessions;
  - Cloud Run, service bima-desk-a2a (scripts/deploy_desk_a2a.sh): A2A for
    the voice agent and for Gemini Enterprise's A2A registration (A2UI cards);
    sessions in Cloud SQL (SESSION_SERVICE_URI=cloudsql://), APP_URL = its URL.

Run locally from desk_runtime/ (after `python scripts/deploy_desk.py --dry-run`,
which copies bima_buddy/ and claims_desk/ in here):
    uvicorn app.fast_api_app:app --port 8000
"""

import contextlib
import os
from collections.abc import AsyncIterator

from a2a.server.tasks import InMemoryTaskStore
from fastapi import FastAPI
from google.adk.cli.fast_api import get_fast_api_app
from google.adk.apps import App
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService

from app.app_utils import services
from app.app_utils.a2a import _default_capabilities, attach_a2a_routes
from app.app_utils.reasoning_engine_adapter import attach_reasoning_engine_routes

otel_to_cloud = os.environ.get("GOOGLE_CLOUD_AGENT_ENGINE_ENABLE_TELEMETRY", "").lower() in ("true", "1")

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """At start-up: builds the ADK runner and adds the A2A routes (/a2a/app, /a2a/case_status)."""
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

    # With A2UI_CARDS=true (Cloud Run, bima-desk-a2a) the card advertises A2UI
    # v0.9 and pre-auth drafts go out as cards with buttons (claims_desk/cards.py).
    from google.adk.a2a.executor.config import A2aAgentExecutorConfig

    from bima_buddy.config import get_settings
    from claims_desk.cards import a2ui_extension, with_a2ui_cards

    capabilities, executor_config = None, None
    if get_settings().a2ui_cards:
        capabilities = _default_capabilities()
        capabilities.extensions.append(a2ui_extension())
        executor_config = A2aAgentExecutorConfig(gen_ai_part_converter=with_a2ui_cards)
    await attach_a2a_routes(
        app,
        agent=root_agent,
        runner=runner,
        task_store=InMemoryTaskStore(),
        rpc_path=f"/a2a/{adk_app.name}",
        capabilities=capabilities,
        executor_config=executor_config,
    )

    # The family's voice agent asks this one (read-only, no model). Its runs
    # need no history, so they are not saved.
    from claims_desk.case_status import case_status_agent

    await attach_a2a_routes(
        app,
        agent=case_status_agent,
        runner=Runner(
            app=App(name="case_status", root_agent=case_status_agent),
            session_service=InMemorySessionService(),
            auto_create_session=True,
        ),
        task_store=InMemoryTaskStore(),
        rpc_path="/a2a/case_status",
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
