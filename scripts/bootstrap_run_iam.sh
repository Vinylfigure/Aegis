#!/usr/bin/env bash
# Idempotent: grant the runtime IAM needed for collection to run IN GCP as the
# least-privilege collector SA (runtime SoD), plus a scheduler SA to invoke the job.
# Reviewed, allowlisted (PRD §9/§10). No keys.
#
#   * collector SA  -> bigquery.dataEditor + bigquery.jobUser (BQ index insert +
#                      the prior-state query in run._load_prev_state) and
#                      pubsub.publisher on the run topic (alert fan-out)
#   * scheduler SA  -> run.invoker (so Cloud Scheduler can run the collector job)
#
# Usage: bash scripts/bootstrap_run_iam.sh
set -euo pipefail

PROJECT="${AEGIS_PROJECT:-aegis-8472}"
REGION="${AEGIS_REGION:-europe-west1}"
TOPIC="${AEGIS_TOPIC:-aegis-runs}"
JOB="${AEGIS_RUN_JOB:-aegis-collector}"
COLLECTOR_SA="aegis-collector@${PROJECT}.iam.gserviceaccount.com"
SCHEDULER_SA_NAME="aegis-scheduler"
SCHEDULER_SA="${SCHEDULER_SA_NAME}@${PROJECT}.iam.gserviceaccount.com"

echo "[1/4] Ensure Scheduler + Run APIs enabled..."
gcloud services enable cloudscheduler.googleapis.com run.googleapis.com --project "$PROJECT"

echo "[2/4] Collector SA -> BigQuery index + Pub/Sub publish roles..."
for ROLE in roles/bigquery.dataEditor roles/bigquery.jobUser; do
  gcloud projects add-iam-policy-binding "$PROJECT" \
    --member="serviceAccount:${COLLECTOR_SA}" --role="$ROLE" --condition=None >/dev/null
done
gcloud pubsub topics add-iam-policy-binding "$TOPIC" --project "$PROJECT" \
  --member="serviceAccount:${COLLECTOR_SA}" --role="roles/pubsub.publisher" >/dev/null

echo "[3/4] Scheduler SA (Cloud Scheduler -> Cloud Run Job invoker)..."
gcloud iam service-accounts describe "$SCHEDULER_SA" --project "$PROJECT" >/dev/null 2>&1 || \
  gcloud iam service-accounts create "$SCHEDULER_SA_NAME" --project "$PROJECT" \
    --display-name "Aegis Cloud Scheduler invoker"

echo "[4/4] Scheduler SA -> run.invoker (job-scoped if the job exists, else project-scoped)..."
if gcloud run jobs describe "$JOB" --region "$REGION" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud run jobs add-iam-policy-binding "$JOB" --region "$REGION" --project "$PROJECT" \
    --member="serviceAccount:${SCHEDULER_SA}" --role="roles/run.invoker" >/dev/null
  echo "  scoped run.invoker to job ${JOB}."
else
  gcloud projects add-iam-policy-binding "$PROJECT" \
    --member="serviceAccount:${SCHEDULER_SA}" --role="roles/run.invoker" --condition=None >/dev/null
  echo "  job not deployed yet — granted project-level run.invoker (re-run after deploy to scope it)."
fi

cat <<EOF

== Runtime IAM ready ==
  Collector SA : ${COLLECTOR_SA}
                 + bigquery.dataEditor, bigquery.jobUser, pubsub.publisher(${TOPIC})
                 (already had read viewers + write-once to the evidence bucket)
  Scheduler SA : ${SCHEDULER_SA} -> run.invoker
EOF
