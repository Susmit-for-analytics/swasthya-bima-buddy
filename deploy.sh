#!/usr/bin/env bash
# Deploys Swasthya-Bima Buddy to Cloud Run from source.
#
# Cloud Build uploads this folder, builds the image with our Dockerfile,
# pushes it to Artifact Registry (cloud-run-source-deploy) and starts a new
# Cloud Run revision. Used by hand and by GitHub Actions.
#
# Run (Windows cmd, uses Git Bash; plain `bash` in cmd is WSL):
#   "C:\Program Files\Git\bin\bash.exe" deploy.sh
# Run (macOS/Linux/GitHub Actions):
#   bash deploy.sh
#
# The project comes from GCP_PROJECT if set (GitHub Actions sets it),
# otherwise from `gcloud config get-value project`.

# Stop on the first error, on unset variables, and on failures inside pipes.
set -euo pipefail

PROJECT="${GCP_PROJECT:-$(gcloud config get-value project 2>/dev/null)}"
REGION="us-central1"
SERVICE="bima-buddy"
RUNTIME_SA="bima-buddy-sa@${PROJECT}.iam.gserviceaccount.com"

echo "Deploying ${SERVICE} to project ${PROJECT}, region ${REGION}"

# --source .                  build from this folder with our Dockerfile
# --service-account           run as bima-buddy-sa (only the roles it needs)
# (no access flag)            a deploy keeps the service's current access: public
#                             for the judging week, set once by hand (DEVELOPER_SETUP.md)
# --timeout 3600              a voice call is one long WebSocket request;
#                             the default 5 minutes would cut it (max 60)
# --session-affinity          keep a caller on the same instance: the e-card
#                             photo (artifact) is kept in that instance's memory
# --memory / --cpu            room for audio streaming and the ADK server
# --concurrency 20            at most 20 calls per instance (default 80)
# --max-instances 5           cap the cost
# --set-env-vars              project for Cloud Trace; turn tracing on;
#                             save conversations in Cloud SQL (bima_buddy/sessions.py)
# --quiet                     never stop to ask a question (needed in CI)
gcloud run deploy "${SERVICE}" \
  --source . \
  --project "${PROJECT}" \
  --region "${REGION}" \
  --service-account "${RUNTIME_SA}" \
  --timeout 3600 \
  --session-affinity \
  --memory 2Gi \
  --cpu 2 \
  --concurrency 20 \
  --max-instances 5 \
  --set-env-vars "GOOGLE_CLOUD_PROJECT=${PROJECT},TRACE_TO_CLOUD=true,SESSION_DB_URL=cloudsql://" \
  --quiet
