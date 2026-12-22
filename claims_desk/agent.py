"""Claims Desk agent: the supervisor that desk staff chat with.

A text agent on Gemini 4 Hydrogen for hospital insurance-desk staff and
insurer claims officers, deployed on Agent Runtime and registered in the
Gemini Enterprise app. It routes each request to a specialist:

    open_handoffs, update_handoff    the families' callback requests (Cloud SQL)
    recent_claims                    claim intimations made through Buddy (Cloud SQL)
    preauth_drafts, review_preauth   cashless pre-auth drafts: approve (submit to
                                     the TPA) or return to the family (Cloud SQL)
    policy_expert                    policy wordings, with the clause (Agent Search)
    estimate_out_of_pocket           deterministic money maths
    insights                         analytics for insurers over anonymised
                                     conversations (BigQuery, claims_desk/insights.py)

"One brain, two channels": families talk to the voice agent (bima_buddy),
staff chat with this one, and both use the same Policy Expert, estimator and
database.

Run locally from the project root:
    adk web --no-reload
then select `claims_desk` and type, for example, "Show the callback queue".
"""

from google.adk.agents import LlmAgent
from google.adk.apps import App
from google.adk.tools import AgentTool

from bima_buddy.guardrails import desk_guard
from bima_buddy.models import reasoning_model
from bima_buddy.policy_expert import policy_expert
from bima_buddy.tools import estimate_out_of_pocket

from .cards import on_card_action
from .insights import insights_agent
from .prompts import CLAIMS_DESK_INSTRUCTION
from .tools import open_handoffs, preauth_drafts, recent_claims, review_preauth, update_handoff

root_agent = LlmAgent(
    name="claims_desk",
    model=reasoning_model(),
    description=(
        "Claims desk assistant for hospital insurance-desk staff: the family "
        "callback queue with next best actions, claim intimations, cashless "
        "pre-auth drafts to approve or return, policy "
        "rules with clause citations, out-of-pocket estimates, and insights "
        "for insurers from anonymised conversations."
    ),
    instruction=CLAIMS_DESK_INSTRUCTION,
    # A2UI button clicks (Approve / Return) run without the model.
    before_agent_callback=on_card_action,
    tools=[
        open_handoffs,
        update_handoff,
        recent_claims,
        preauth_drafts,
        review_preauth,
        AgentTool(agent=policy_expert),
        estimate_out_of_pocket,
        AgentTool(agent=insights_agent),
    ],
)

# Served by adk web locally, with Model Armor on prompts, replies and tool
# results. On Agent Runtime, desk_runtime/app/agent.py wraps root_agent the same way.
app = App(name="claims_desk", root_agent=root_agent, plugins=desk_guard())
