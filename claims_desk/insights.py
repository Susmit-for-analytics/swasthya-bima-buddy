"""Insights agent: analytics for insurers over anonymised conversations (BigQuery).

A text agent on Gemini 4 Hydrogen that answers questions such as "which
clauses do families misunderstand most?", "language mix this week?" or
"forecast next week's volume" from the BigQuery dataset filled by
scripts/load_insights.py. The Claims Desk calls it as a tool, so insurer
staff reach it through the same agent in Gemini Enterprise.

Tools come from ADK's BigQueryToolset:
    execute_sql, get_table_info   plain SQL over the dataset
    ask_data_insights             Conversational Analytics API (Gemini Data Analytics)
    forecast                      AI.FORECAST (TimesFM) on the daily view
    detect_anomalies              ARIMA_PLUS + ML.DETECT_ANOMALIES

Read-only by design: the service account has BigQuery Data Viewer on this
dataset only, and the toolset runs in PROTECTED write mode, so the only
thing it can create is the temporary model detect_anomalies needs, inside
its own BigQuery session. Permanent tables cannot be changed.
"""

import google.auth
from google.adk.agents import LlmAgent
from google.adk.integrations.bigquery import BigQueryCredentialsConfig, BigQueryToolset
from google.adk.integrations.bigquery.config import BigQueryToolConfig, WriteMode
from google.auth.credentials import AnonymousCredentials
from google.genai import types

from bima_buddy.config import get_settings
from bima_buddy.models import reasoning_model

from .prompts import insights_instruction

INSIGHTS_TOOLS = ["execute_sql", "get_table_info", "ask_data_insights", "forecast", "detect_anomalies"]


def _credentials():
    """Application Default Credentials: the service account on Agent Runtime, your login locally."""
    try:
        credentials, _ = google.auth.default()
    except google.auth.exceptions.DefaultCredentialsError:
        credentials = AnonymousCredentials()  # tests and CI without a login: no call is made
    return credentials


def bigquery_toolset() -> BigQueryToolset:
    """The read-only BigQuery tools for the Insights agent: our dataset only, 1 GB per query."""
    settings = get_settings()
    return BigQueryToolset(
        tool_filter=INSIGHTS_TOOLS,
        credentials_config=BigQueryCredentialsConfig(credentials=_credentials()),
        bigquery_tool_config=BigQueryToolConfig(
            write_mode=WriteMode.PROTECTED,
            compute_project_id=settings.project,
            default_project_id=settings.project,
            default_dataset_id=settings.insights_dataset,
            location=settings.insights_location,
            maximum_bytes_billed=1_000_000_000,  # 1 GB per query, a cost guard
            max_query_result_rows=50,
            application_name="bima-insights",
        ),
    )


settings = get_settings()
insights_agent = LlmAgent(
    name="insights",
    model=reasoning_model(),
    description=(
        "Analytics for insurers over anonymised family conversations in BigQuery: "
        "misunderstood clauses, denial reasons, hand-off reasons, language mix, "
        "first-contact resolution, forecasts and anomalies."
    ),
    instruction=insights_instruction(
        f"{settings.project or 'YOUR_PROJECT_ID'}.{settings.insights_dataset}"
    ),
    tools=[bigquery_toolset()],
    # Low thinking: the SQL is simple, and desk staff are waiting for the answer.
    generate_content_config=types.GenerateContentConfig(
        thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW)
    ),
)
