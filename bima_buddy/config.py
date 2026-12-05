# Author: Susmit Banerjee
# Date: 2026-12-04

"""Central configuration: plain settings and secrets, in one place.

Plain settings (model IDs, locations, resource names) have defaults here and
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
    judge_model: str
    text_location: str


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(
        project=_detect_project(),
        live_model=os.getenv("LIVE_MODEL", "gemini-3.8-live"),
        live_location=os.getenv("LIVE_LOCATION", "us-central1"),
        reasoning_model=os.getenv("REASONING_MODEL", "gemini-4-hydrogen"),
        vision_model=os.getenv("VISION_MODEL", "gemini-3.8-flash"),
        judge_model=os.getenv("JUDGE_MODEL", "gemini-4-carbon"),
        text_location=os.getenv("TEXT_LOCATION", "global"),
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
