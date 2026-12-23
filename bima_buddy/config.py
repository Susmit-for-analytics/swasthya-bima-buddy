"""Central configuration: plain settings and secrets, in one place.

Plain settings (model IDs, locations, the policy data store) have defaults here and
can be overridden by environment variables. Cloud Run sets them at deploy
time with --set-env-vars; locally an optional .env can override them.

Secrets (database password, API keys, OAuth client secret) never live in
code, .env or environment variables. get_secret() always reads them from
Secret Manager through its API:
  - locally, with your gcloud login (Application Default Credentials);
  - on Cloud Run, with the service's own service account, which needs the
    roles/secretmanager.secretAccessor role.
Each secret is fetched once per process and then cached in memory.

The project ID comes from GOOGLE_CLOUD_PROJECT if set, otherwise from
Application Default Credentials (`gcloud auth application-default login`).
"""

import os
from dataclasses import dataclass
from functools import lru_cache

import google.auth


def _detect_project() -> str | None:
    """The Google Cloud project: GOOGLE_CLOUD_PROJECT, else the one from the gcloud login (ADC)."""
    project = os.getenv("GOOGLE_CLOUD_PROJECT")
    if project:
        return project
    try:
        _, project = google.auth.default()
    except google.auth.exceptions.DefaultCredentialsError:
        project = None
    return project


@dataclass(frozen=True)
class Settings:
    """Non-secret settings. Every field can be overridden by an env var of the same name."""

    project: str | None
    # Models, all served by Gemini Enterprise Agent Platform.
    live_model: str
    live_location: str
    reasoning_model: str
    vision_model: str
    text_location: str
    # Agent Search (Vertex AI Search) data store with the insurer policy wordings.
    policy_datastore: str
    # Cloud SQL for PostgreSQL (claims). The password is a secret: see get_secret().
    db_instance: str  # connection name, PROJECT:REGION:INSTANCE
    db_name: str
    db_user: str
    db_password_secret: str  # name of the secret in Secret Manager
    # BigQuery dataset with the anonymised conversation records (Insights agent).
    insights_dataset: str
    insights_location: str
    # Model Armor template that screens prompts, replies and tool results
    # (guardrails.py); MODEL_ARMOR=off turns the screening off.
    model_armor_template: str
    model_armor: bool
    # Gmail: the sender's OAuth token is a secret (scripts/gmail_authorize.py).
    gmail_oauth_secret: str
    gmail_sender_name: str
    # Answer cache for the Policy Expert (answer_cache.py): pgvector in Cloud SQL.
    # ANSWER_CACHE=off turns it off. Bump WORDING_VERSION when the policy PDFs
    # in the data store change: old answers are then never served again.
    answer_cache: bool
    embedding_model: str
    cache_similarity: float
    cache_wait_seconds: float
    cache_days: int
    wording_version: str
    # The Claims Desk on Cloud Run (bima-desk-a2a), asked over A2A for a
    # family's case status (tools/case_status.py). deploy.sh sets it.
    desk_a2a_url: str | None
    # The desk on Cloud Run sends pre-auth drafts as A2UI cards with buttons
    # (claims_desk/cards.py); Gemini Enterprise draws them over A2A only.
    a2ui_cards: bool
    # bima-doc-ingest on Cloud Run: reads a family's PDF (doc_ingest/). deploy.sh sets it.
    doc_ingest_url: str | None


# The data store's ID, as shown on its Details page in the console.
POLICY_DATASTORE_ID = "bima-policy-wordings_1796466154005"

# The Cloud SQL instance, in us-central1 next to the Cloud Run service.
DB_INSTANCE_ID = "bima-buddy-sql-instance"
DB_REGION = "us-central1"

# The Model Armor template, in us-central1 next to both services.
MODEL_ARMOR_TEMPLATE_ID = "bima-buddy-shield"
MODEL_ARMOR_LOCATION = "us-central1"


def _policy_datastore(project: str | None) -> str:
    """Full resource name of the policy-wording data store (global location)."""
    return os.getenv(
        "POLICY_DATASTORE",
        f"projects/{project or 'YOUR_PROJECT_ID'}/locations/global/collections/"
        f"default_collection/dataStores/{POLICY_DATASTORE_ID}",
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """All settings, each from its environment variable or the default written here."""
    project = _detect_project()
    return Settings(
        project=project,
        live_model=os.getenv("LIVE_MODEL", "gemini-3.8-live"),
        live_location=os.getenv("LIVE_LOCATION", "us-central1"),
        reasoning_model=os.getenv("REASONING_MODEL", "gemini-4-hydrogen"),
        vision_model=os.getenv("VISION_MODEL", "gemini-3.8-flash"),
        text_location=os.getenv("TEXT_LOCATION", "global"),
        policy_datastore=_policy_datastore(project),
        db_instance=os.getenv(
            "DB_INSTANCE", f"{project or 'YOUR_PROJECT_ID'}:{DB_REGION}:{DB_INSTANCE_ID}"
        ),
        db_name=os.getenv("DB_NAME", "bima_buddy"),
        db_user=os.getenv("DB_USER", "bima_app"),
        db_password_secret=os.getenv("DB_PASSWORD_SECRET", "bima-buddy-db-password"),
        insights_dataset=os.getenv("INSIGHTS_DATASET", "bima_insights"),
        insights_location=os.getenv("INSIGHTS_LOCATION", "US"),
        model_armor_template=os.getenv(
            "MODEL_ARMOR_TEMPLATE",
            f"projects/{project or 'YOUR_PROJECT_ID'}/locations/{MODEL_ARMOR_LOCATION}"
            f"/templates/{MODEL_ARMOR_TEMPLATE_ID}",
        ),
        model_armor=os.getenv("MODEL_ARMOR", "on").lower() not in ("off", "false", "0"),
        gmail_oauth_secret=os.getenv("GMAIL_OAUTH_SECRET", "bima-buddy-gmail-oauth"),
        gmail_sender_name=os.getenv("GMAIL_SENDER_NAME", "Swasthya-Bima Buddy"),
        answer_cache=os.getenv("ANSWER_CACHE", "on").lower() not in ("off", "false", "0"),
        embedding_model=os.getenv("EMBEDDING_MODEL", "gemini-embedding-2"),
        # Measured on 22 Dec (English, the question without the plan): the same
        # question in other words 0.919 to 0.963; a different question at most
        # 0.812 ("room rent limit and co-pay?" vs "room rent limit?").
        cache_similarity=float(os.getenv("CACHE_SIMILARITY", "0.90")),
        # Longest the cache may hold up a question (a cold start takes ~19 s).
        cache_wait_seconds=float(os.getenv("CACHE_WAIT_SECONDS", "5")),
        cache_days=int(os.getenv("CACHE_DAYS", "30")),
        wording_version=os.getenv("WORDING_VERSION", "2026-12-05"),
        desk_a2a_url=os.getenv("DESK_A2A_URL") or None,
        a2ui_cards=os.getenv("A2UI_CARDS", "false").lower() == "true",
        doc_ingest_url=os.getenv("DOC_INGEST_URL") or None,
    )


@lru_cache(maxsize=1)
def _secret_client():
    from google.cloud import secretmanager

    return secretmanager.SecretManagerServiceClient()


@lru_cache(maxsize=None)
def get_secret(name: str, version: str = "latest") -> str:
    """Returns a secret's value from Secret Manager.

    The same code path runs locally and on Cloud Run: an API call to Secret
    Manager in this project, authenticated with Application Default
    Credentials. The value is cached for the life of the process.

    Args:
        name: Secret ID in Secret Manager, for example "db-password".
        version: Secret version, "latest" by default.

    Returns:
        The secret value as a string.

    Raises:
        RuntimeError: If the project cannot be detected or the secret cannot be read.
    """
    project = get_settings().project
    if not project:
        raise RuntimeError(
            "No Google Cloud project found. Run `gcloud auth application-default login` "
            "and `gcloud config set project YOUR_PROJECT_ID`."
        )

    path = f"projects/{project}/secrets/{name}/versions/{version}"
    try:
        response = _secret_client().access_secret_version(request={"name": path})
    except Exception as exc:  # NotFound, PermissionDenied
        raise RuntimeError(f"Could not read secret '{name}' from Secret Manager: {exc}") from exc
    return response.payload.data.decode("utf-8")
