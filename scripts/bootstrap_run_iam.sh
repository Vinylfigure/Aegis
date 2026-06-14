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
EVIDENCE_BUCKET="${AEGIS_EVIDENCE_BUCKET:-aegis-evidence-${PROJECT}}"
CENTRAL_BUCKET="${AEGIS_CENTRAL_BUCKET:-aegis-central-logs-${PROJECT}}"
COLLECTOR_SA="aegis-collector@${PROJECT}.iam.gserviceaccount.com"
SCHEDULER_SA_NAME="aegis-scheduler"
SCHEDULER_SA="${SCHEDULER_SA_NAME}@${PROJECT}.iam.gserviceaccount.com"
BUCKET_ROLE_ID="aegisBucketAuditor"   # role IDs can't contain dots; title = aegis.bucketAuditor

echo "[1/6] Ensure Scheduler + Run APIs enabled..."
gcloud services enable cloudscheduler.googleapis.com run.googleapis.com --project "$PROJECT"

echo "[2/6] Collector SA -> BigQuery index + Pub/Sub publish roles..."
for ROLE in roles/bigquery.dataEditor roles/bigquery.jobUser; do
  gcloud projects add-iam-policy-binding "$PROJECT" \
    --member="serviceAccount:${COLLECTOR_SA}" --role="$ROLE" --condition=None >/dev/null
done
gcloud pubsub topics add-iam-policy-binding "$TOPIC" --project "$PROJECT" \
  --member="serviceAccount:${COLLECTOR_SA}" --role="roles/pubsub.publisher" >/dev/null

echo "[3/6] Collector SA -> bucket-auditor (read bucket config/IAM + sample evidence)..."
# Least-privilege custom role so the DEPLOYED job reads real AU-11/SC-28(1)/AU-9(4)
# verdicts (bucket retention/lock/IAM) and re-performs AU-9(3) (sample one evidence
# object + recompute its hash). READ-ONLY — no create/delete/overwrite, so WORM SoD
# holds (a separate admin owns the lock; the collector cannot weaken its own store).
BUCKET_PERMS="storage.buckets.get,storage.buckets.getIamPolicy,storage.objects.get,storage.objects.list"
if gcloud iam roles describe "$BUCKET_ROLE_ID" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud iam roles update "$BUCKET_ROLE_ID" --project "$PROJECT" \
    --permissions="$BUCKET_PERMS" --stage=GA >/dev/null
else
  gcloud iam roles create "$BUCKET_ROLE_ID" --project "$PROJECT" \
    --title="aegis.bucketAuditor" --stage=GA \
    --description="Read-only bucket config/IAM + evidence-object sampling for Aegis verdicts" \
    --permissions="$BUCKET_PERMS" >/dev/null
fi
for B in "$CENTRAL_BUCKET" "$EVIDENCE_BUCKET"; do
  gcloud storage buckets add-iam-policy-binding "gs://${B}" \
    --member="serviceAccount:${COLLECTOR_SA}" \
    --role="projects/${PROJECT}/roles/${BUCKET_ROLE_ID}" >/dev/null
done

echo "[4/6] Collector SA -> orgpolicy viewer (CM-5 preventive-guardrail evidence)..."
# Lets the deployed job read Org Policies so CM-5 is a real verdict (truthful FAIL when
# none configured) rather than UNKNOWN. IAM-Deny read is best-effort in the collector.
gcloud projects add-iam-policy-binding "$PROJECT" \
  --member="serviceAccount:${COLLECTOR_SA}" --role="roles/orgpolicy.policyViewer" \
  --condition=None >/dev/null

echo "[5/6] Scheduler SA (Cloud Scheduler -> Cloud Run Job invoker)..."
gcloud iam service-accounts describe "$SCHEDULER_SA" --project "$PROJECT" >/dev/null 2>&1 || \
  gcloud iam service-accounts create "$SCHEDULER_SA_NAME" --project "$PROJECT" \
    --display-name "Aegis Cloud Scheduler invoker"

echo "[6/6] Scheduler SA -> run.invoker (job-scoped if the job exists, else project-scoped)..."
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
                 + aegis.bucketAuditor on gs://${CENTRAL_BUCKET}, gs://${EVIDENCE_BUCKET}
                   (storage.buckets.get/getIamPolicy + objects.get/list — read-only)
                 + orgpolicy.policyViewer (CM-5 evidence)
                 (already had read viewers + write-once to the evidence bucket)
  Scheduler SA : ${SCHEDULER_SA} -> run.invoker
EOF
