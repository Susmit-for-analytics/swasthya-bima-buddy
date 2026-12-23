#!/usr/bin/env bash
# Deploys bima-doc-ingest to Cloud Run: Docling parsing of the PDFs families
# attach in the chat (doc_ingest/). Private: only the voice app's service
# account may call it (roles/run.invoker, DEVELOPER_SETUP.md step 5a).
#
# Run (Windows cmd, uses Git Bash):
#   "C:\Program Files\Git\bin\bash.exe" scripts/deploy_doc_ingest.sh
# Run (macOS/Linux/GitHub Actions):
#   bash scripts/deploy_doc_ingest.sh

set -euo pipefail

PROJECT="${GCP_PROJECT:-$(gcloud config get-value project 2>/dev/null)}"
REGION="us-central1"
SERVICE="bima-doc-ingest"
RUNTIME_SA="bima-buddy-sa@${PROJECT}.iam.gserviceaccount.com"

# Fresh copies of what the service imports and installs (bima_buddy: the
# database, embeddings and storage code it shares with the voice app).
rm -rf doc_ingest/bima_buddy
cp -r bima_buddy doc_ingest/bima_buddy
cp requirements.txt doc_ingest/shared-requirements.txt
find doc_ingest -name __pycache__ -type d -prune -exec rm -rf {} +

echo "Deploying ${SERVICE} to project ${PROJECT}, region ${REGION}"

# --source doc_ingest     build doc_ingest/Dockerfile (Docling, CPU PyTorch, Tesseract)
# (no access flag)       new services are private; access is set by hand
# --memory 4Gi --cpu 2   Docling's layout and table models run on the CPU
# --timeout 300          a long PDF takes a minute or two
# --max-instances 2      uploads are rare; cap the cost (scales to zero)
gcloud run deploy "${SERVICE}" \
  --source doc_ingest \
  --project "${PROJECT}" \
  --region "${REGION}" \
  --service-account "${RUNTIME_SA}" \
  --memory 4Gi \
  --cpu 2 \
  --timeout 300 \
  --concurrency 4 \
  --max-instances 2 \
  --set-env-vars "GOOGLE_CLOUD_PROJECT=${PROJECT},GOOGLE_GENAI_USE_ENTERPRISE=true,DB_INSTANCE=${PROJECT}:${REGION}:bima-buddy-sql-instance" \
  --quiet
