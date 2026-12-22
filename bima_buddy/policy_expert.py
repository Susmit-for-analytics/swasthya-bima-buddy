"""Policy Expert: answers policy questions from the insurers' own wordings.

A text agent on Gemini 4 Hydrogen whose only tool is VertexAiSearchTool, which
searches the Agent Search (Vertex AI Search) data store holding the policy
wording PDFs. Gemini runs the search inside the model call (grounding), so
every answer comes from the documents, not from the model's memory.

VertexAiSearchTool must be the only tool in its agent, and a Live (voice)
session cannot hand over to a text model. So the voice agent does not get this
agent as a sub-agent: it calls it as a tool, through AgentTool (see agent.py).

The data store's full resource name comes from config.py (POLICY_DATASTORE).
The service account needs roles/discoveryengine.viewer to search it.

Answers are cached (answer_cache.py): a question already answered for the same
plan and reply language is answered from Cloud SQL in about a second, without
a search. Both the voice agent and the Claims Desk use this same agent, so
they share the cache.
"""

from google.adk.agents import LlmAgent
from google.adk.tools import VertexAiSearchTool
from google.genai import types

from .answer_cache import answer_from_cache, save_to_cache
from .config import get_settings
from .models import reasoning_model
from .prompts import POLICY_EXPERT_INSTRUCTION

policy_expert = LlmAgent(
    name="policy_expert",
    model=reasoning_model(),
    # The voice agent reads this description to decide when to call the tool.
    description=(
        "Answers questions about a health-insurance policy's rules (coverage, "
        "waiting periods, room-rent limit, co-pay, exclusions, sub-limits, "
        "cashless or reimbursement) from the insurer's policy wording, and "
        "names the clause. Input: one question naming insurer and plan, "
        "starting with the reply language, e.g. 'Reply in Hindi. ...'. "
        "Answers in Hindi, Bengali, English or Hinglish."
    ),
    instruction=POLICY_EXPERT_INSTRUCTION,
    tools=[VertexAiSearchTool(data_store_id=get_settings().policy_datastore)],
    before_agent_callback=answer_from_cache,  # a cached answer skips the search
    after_model_callback=save_to_cache,  # a new answer with its Source line is saved
    # LOW thinking: the family waits in silence while this runs. Measured on the
    # same Bengali co-payment question: default 42 to 68 s, LOW 11 to 28 s,
    # both with the clause and the Source line. (MINIMAL is refused by the model.)
    generate_content_config=types.GenerateContentConfig(
        thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW)
    ),
)
