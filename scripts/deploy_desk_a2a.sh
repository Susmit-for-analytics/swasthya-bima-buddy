#!/usr/bin/env bash
# Deploys the Claims Desk container (desk_runtime/) to Cloud Run as
# bima-desk-a2a: the desk over A2A, for the family's voice agent (read-only
# /a2a/case_status) and for Gemini Enterprise's A2A registration (/a2a/app,
# A2UI cards). The same container also runs on Agent Runtime
# (scripts/deploy_desk.py) for Gemini Enterprise's ADK registration.
#
# Private: no public access. Who may call it is set once by hand
# (roles/run.invoker, DEVELOPER_SETUP.md "Step 4").
#
# Run (Windows cmd, uses Git Bash):
#   "C:\Program Files\Git\bin\bash.exe" scripts/deploy_desk_a2a.sh
# Run (macOS/Linux/GitHub Actions):
#   bash scripts/deploy_desk_a2a.sh

set -euo pipefail

PROJECT="${GCP_PROJECT:-$(gcloud config get-value project 2>/dev/null)}"
REGION="us-central1"
SERVICE="bima-desk-a2a"
RUNTIME_SA="bima-buddy-sa@${PROJECT}.iam.gserviceaccount.com"

# Fresh copies of the packages the desk imports (as scripts/deploy_desk.py does).
for pkg in bima_buddy claims_desk; do
  rm -rf "desk_runtime/${pkg}"
  cp -r "${pkg}" "desk_runtime/${pkg}"
done
find desk_runtime -name __pycache__ -type d -prune -exec rm -rf {} +

# The service's own URL goes into its A2A agent card (APP_URL).
URL="$(gcloud run services describe "${SERVICE}" --project "${PROJECT}" \
  --region "${REGION}" --format 'value(status.url)' 2>/dev/null || true)"

echo "Deploying ${SERVICE} to project ${PROJECT}, region ${REGION}"

# --source desk_runtime        build desk_runtime/Dockerfile (the Agent Runtime image)
# (no access flag)            new services are private; access is set by hand
# --set-env-vars              Agent Platform models; Cloud SQL by project ID;
#                             desk conversations in Cloud SQL; pre-auth drafts as A2UI
#                             cards (Gemini Enterprise over A2A); its URL for the card
# --min-instances 1           one instance always warm: a cold start takes ~27 s
#                             (package imports), longer than the voice tool waits (20 s)
# --max-instances 3           staff traffic is small; cap the cost
gcloud run deploy "${SERVICE}" \
  --source desk_runtime \
  --project "${PROJECT}" \
  --region "${REGION}" \
  --service-account "${RUNTIME_SA}" \
  --memory 2Gi \
  --cpu 1 \
  --concurrency 8 \
  --min-instances 1 \
  --max-instances 3 \
  --set-env-vars "GOOGLE_CLOUD_PROJECT=${PROJECT},GOOGLE_GENAI_USE_ENTERPRISE=true,DB_INSTANCE=${PROJECT}:${REGION}:bima-buddy-sql-instance,SESSION_SERVICE_URI=cloudsql://,A2UI_CARDS=true,APP_URL=${URL}" \
  --quiet

# First deploy: the URL exists only now, so put it into the agent card.
if [ -z "${URL}" ]; then
  URL="$(gcloud run services describe "${SERVICE}" --project "${PROJECT}" \
    --region "${REGION}" --format 'value(status.url)')"
  gcloud run services update "${SERVICE}" --project "${PROJECT}" --region "${REGION}" \
    --update-env-vars "APP_URL=${URL}" --quiet
fi
echo "Desk A2A: ${URL}/a2a/app (staff), ${URL}/a2a/case_status (voice agent)"
