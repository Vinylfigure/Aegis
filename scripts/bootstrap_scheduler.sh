#!/usr/bin/env bash
# Idempotent: the CONTINUOUS-COLLECTION triggers (PRD §2, CA-7 / evidence freshness).
#   * Cloud Scheduler -> invokes the aegis-collector Cloud Run Job on a cron floor
#   * Cloud Asset Inventory feed -> Pub/Sub topic (event-driven "new/changed resource")
# Reviewed, allowlisted. No keys. Run AFTER the collector job is deployed (deploy.yml).
#
# Usage: bash scripts/bootstrap_scheduler.sh
set -euo pipefail

PROJECT="${AEGIS_PROJECT:-aegis-8472}"
REGION="${AEGIS_REGION:-europe-west1}"
ORG_ID="${AEGIS_ORG_ID:?set AEGIS_ORG_ID to your GCP org id (see .env.example)}"
JOB="${AEGIS_RUN_JOB:-aegis-collector}"
SCHED_JOB="${AEGIS_SCHED_JOB:-aegis-collector-schedule}"
CRON="${AEGIS_SCHED_CRON:-0 * * * *}"   # hourly floor (configurable)
SCHEDULER_SA="aegis-scheduler@${PROJECT}.iam.gserviceaccount.com"
FEED="${AEGIS_ASSET_FEED:-aegis-asset-feed}"
FEED_TOPIC="${AEGIS_ASSET_FEED_TOPIC:-aegis-asset-feed}"

# Cloud Run Jobs :run REST endpoint — Scheduler hits it with an OAuth token (it is a
# *.googleapis.com endpoint, so OAuth not OIDC).
URI="https://${REGION}-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/${PROJECT}/jobs/${JOB}:run"

echo "[1/3] Cloud Scheduler -> run Cloud Run Job ${JOB} (cron: '${CRON}')..."
if gcloud scheduler jobs describe "$SCHED_JOB" --location "$REGION" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud scheduler jobs update http "$SCHED_JOB" --location "$REGION" --project "$PROJECT" \
    --schedule="$CRON" --uri="$URI" --http-method=POST \
    --oauth-service-account-email="$SCHEDULER_SA" >/dev/null
else
  gcloud scheduler jobs create http "$SCHED_JOB" --location "$REGION" --project "$PROJECT" \
    --schedule="$CRON" --uri="$URI" --http-method=POST \
    --oauth-service-account-email="$SCHEDULER_SA"
fi

echo "[2/3] Pub/Sub topic for the CAI asset feed..."
gcloud pubsub topics describe "$FEED_TOPIC" --project "$PROJECT" >/dev/null 2>&1 || \
  gcloud pubsub topics create "$FEED_TOPIC" --project "$PROJECT"

echo "[3/3] Cloud Asset Inventory feed (org resource changes -> Pub/Sub)..."
# validate: needs joe to hold cloudasset.owner/editor at the org (viewer can't create feeds).
if ! gcloud asset feeds describe "$FEED" --organization="$ORG_ID" >/dev/null 2>&1; then
  gcloud asset feeds create "$FEED" --organization="$ORG_ID" \
    --pubsub-topic="projects/${PROJECT}/topics/${FEED_TOPIC}" \
    --content-type=resource \
    --asset-types="storage.googleapis.com/Bucket,logging.googleapis.com/LogSink,sqladmin.googleapis.com/Instance,compute.googleapis.com/Disk,cloudresourcemanager.googleapis.com/Project" \
    || echo "  ! asset feed create failed (validate flags / org cloudasset permission)." >&2
fi

cat <<EOF

== Continuous-collection triggers ==
  Scheduler job : ${SCHED_JOB} ('${CRON}') -> runs Cloud Run Job ${JOB} as ${SCHEDULER_SA}
  Asset feed    : ${FEED} (org ${ORG_ID}) -> topic ${FEED_TOPIC}
  NOTE: the event TRIGGER (feed message -> scoped jobs.run) is the aegis-trigger
        Cloud Run service — wire it with scripts/bootstrap_trigger.sh after deploy.
        The Scheduler hourly floor remains the completeness baseline; event runs add
        freshness (and are debounced + scoped to stay safe at 20X).
EOF
