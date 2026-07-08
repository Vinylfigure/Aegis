#!/usr/bin/env bash
# Manual rebuild + redeploy of the read-only auditor dashboard (Cloud Run SERVICE).
#
# WHY: CD (.github/workflows/deploy.yml) only fires on push to `main`. To get a dashboard
# fix live from a feature branch WITHOUT merging, rebuild the image + deploy a new revision.
#
# RUN IN AN AUTHENTICATED SHELL (e.g. Cloud Shell), FROM THE REPO ROOT, ON THE FIX BRANCH:
#   git pull && bash scripts/deploy_dashboard.sh
# No SA keys; uses your own gcloud creds. Each run creates a new revision.
set -euo pipefail

PROJECT="${AEGIS_PROJECT:-aegis-8472}"
REGION="${AEGIS_REGION:-europe-west1}"
IMAGE="${AEGIS_IMAGE:-europe-west1-docker.pkg.dev/aegis-8472/aegis/aegis}"
SERVICE="${AEGIS_DASHBOARD_SERVICE:-aegis-dashboard}"
DASHBOARD_EMAIL="aegis-dashboard@${PROJECT}.iam.gserviceaccount.com"

# preflight: the failure last time was "no active account selected"
ACCOUNT="$(gcloud config get-value account 2>/dev/null || true)"
if [[ -z "${ACCOUNT}" || "${ACCOUNT}" == "(unset)" ]]; then
  echo "ERROR: no active gcloud account. Run 'gcloud auth login' (click Authorize in" >&2
  echo "       Cloud Shell), then re-run this script." >&2
  exit 1
fi

TAG="$(git rev-parse --short HEAD 2>/dev/null || echo manual)"
echo "Account : ${ACCOUNT}"
echo "Deploy  : ${SERVICE} -> ${PROJECT}/${REGION}  (image ${IMAGE}:${TAG})"

echo "[1/2] Build & push image via Cloud Build..."
# If this errors 'Cloud Build API has not been used', run:
#   gcloud services enable cloudbuild.googleapis.com --project "${PROJECT}"
gcloud builds submit --tag "${IMAGE}:${TAG}" --project "${PROJECT}" .

echo "[2/2] Deploy new Cloud Run revision..."
gcloud run deploy "${SERVICE}" \
  --image "${IMAGE}:${TAG}" \
  --region "${REGION}" --project "${PROJECT}" \
  --service-account "${DASHBOARD_EMAIL}" \
  --command python --args=-m,aegis.dashboard \
  --no-allow-unauthenticated \
  --set-env-vars "AEGIS_PROJECT=${PROJECT},AEGIS_REGION=${REGION},AEGIS_EVIDENCE_BUCKET=aegis-evidence-${PROJECT},AEGIS_DATASET=aegis_evidence"

echo "Done. New revision live. Re-open the dashboard (run services proxy) and hard-reload."
