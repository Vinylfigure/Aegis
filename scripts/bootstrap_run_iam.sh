#!/usr/bin/env bash
# Idempotent: grant the runtime IAM needed for collection to run IN GCP as the
# least-privilege collector SA (runtime SoD), plus scheduler + trigger SAs to invoke
# the job. Reviewed, allowlisted (PRD §9/§10). No keys.
#
#   * collector SA  -> bigquery.dataEditor + bigquery.jobUser (BQ index insert +
#                      the prior-state query in run._load_prev_state),
#                      pubsub.publisher on the run topic (alert fan-out),
#                      secretmanager.secretAccessor on the Chat webhook (if present),
#                      a read-only aegis.bucketAuditor custom role on the log/evidence
#                      buckets (AU-11/SC-28(1)/AU-9(4) + AU-9(3) re-perform), and
#                      orgpolicy.policyViewer (CM-5 preventive-guardrail evidence)
#   * scheduler SA  -> run.invoker (Cloud Scheduler hourly floor invokes the job)
#   * trigger SA    -> run.invoker + run.viewer (the event subscriber calls jobs.run
#                      and lists executions to debounce)
# run.invoker is scoped to the SPECIFIC job (least privilege) once the job exists.
#
# Usage: bash scripts/bootstrap_run_iam.sh
set -euo pipefail

PROJECT="${AEGIS_PROJECT:-aegis-8472}"
REGION="${AEGIS_REGION:-europe-west1}"
TOPIC="${AEGIS_TOPIC:-aegis-runs}"
JOB="${AEGIS_RUN_JOB:-aegis-collector}"
CHAT_SECRET="${AEGIS_CHAT_SECRET:-aegis-chat-webhook}"
EVIDENCE_BUCKET="${AEGIS_EVIDENCE_BUCKET:-aegis-evidence-${PROJECT}}"
CENTRAL_BUCKET="${AEGIS_CENTRAL_BUCKET:-aegis-central-logs-${PROJECT}}"
BUCKET_ROLE_ID="aegisBucketAuditor"   # role IDs can't contain dots; title = aegis.bucketAuditor
COLLECTOR_SA="aegis-collector@${PROJECT}.iam.gserviceaccount.com"
SCHEDULER_SA_NAME="aegis-scheduler"
SCHEDULER_SA="${SCHEDULER_SA_NAME}@${PROJECT}.iam.gserviceaccount.com"
TRIGGER_SA_NAME="aegis-trigger"
TRIGGER_SA="${TRIGGER_SA_NAME}@${PROJECT}.iam.gserviceaccount.com"

echo "[1/7] Ensure Scheduler + Run + Secret Manager APIs enabled..."
gcloud services enable cloudscheduler.googleapis.com run.googleapis.com \
  secretmanager.googleapis.com --project "$PROJECT"

echo "[2/7] Collector SA -> BigQuery index + Pub/Sub publish + Chat-secret accessor..."
for ROLE in roles/bigquery.dataEditor roles/bigquery.jobUser; do
  gcloud projects add-iam-policy-binding "$PROJECT" \
    --member="serviceAccount:${COLLECTOR_SA}" --role="$ROLE" --condition=None >/dev/null
done
gcloud pubsub topics add-iam-policy-binding "$TOPIC" --project "$PROJECT" \
  --member="serviceAccount:${COLLECTOR_SA}" --role="roles/pubsub.publisher" >/dev/null
# Chat webhook lives in Secret Manager (never in repo/CI). Grant accessor only if the
# operator has created the secret — the demo's Chat notification reads it at runtime.
if gcloud secrets describe "$CHAT_SECRET" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud secrets add-iam-policy-binding "$CHAT_SECRET" --project "$PROJECT" \
    --member="serviceAccount:${COLLECTOR_SA}" --role="roles/secretmanager.secretAccessor" >/dev/null
  echo "  granted collector SA accessor on secret ${CHAT_SECRET}."
else
  echo "  secret ${CHAT_SECRET} not present — skip (create it to enable Chat alerts)."
fi

echo "[3/7] Collector SA -> bucket-auditor (read bucket config/IAM + sample evidence)..."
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

echo "[4/7] Collector SA -> orgpolicy viewer (CM-5 preventive-guardrail evidence)..."
# Lets the deployed job read Org Policies so CM-5 is a real verdict (truthful FAIL when
# none configured) rather than UNKNOWN. IAM-Deny read is best-effort in the collector.
gcloud projects add-iam-policy-binding "$PROJECT" \
  --member="serviceAccount:${COLLECTOR_SA}" --role="roles/orgpolicy.policyViewer" \
  --condition=None >/dev/null

echo "[5/7] Ensure scheduler + trigger service accounts exist..."
gcloud iam service-accounts describe "$SCHEDULER_SA" --project "$PROJECT" >/dev/null 2>&1 || \
  gcloud iam service-accounts create "$SCHEDULER_SA_NAME" --project "$PROJECT" \
    --display-name "Aegis Cloud Scheduler invoker"
gcloud iam service-accounts describe "$TRIGGER_SA" --project "$PROJECT" >/dev/null 2>&1 || \
  gcloud iam service-accounts create "$TRIGGER_SA_NAME" --project "$PROJECT" \
    --display-name "Aegis event-trigger (CAI feed -> jobs.run)"

echo "[6/7] run.invoker scoped to job ${JOB} for scheduler + trigger SAs..."
if gcloud run jobs describe "$JOB" --region "$REGION" --project "$PROJECT" >/dev/null 2>&1; then
  for SA in "$SCHEDULER_SA" "$TRIGGER_SA"; do
    gcloud run jobs add-iam-policy-binding "$JOB" --region "$REGION" --project "$PROJECT" \
      --member="serviceAccount:${SA}" --role="roles/run.invoker" >/dev/null
  done
  # The trigger also LISTS executions (debounce) → run.viewer (job-scoped).
  gcloud run jobs add-iam-policy-binding "$JOB" --region "$REGION" --project "$PROJECT" \
    --member="serviceAccount:${TRIGGER_SA}" --role="roles/run.viewer" >/dev/null
  echo "  scoped run.invoker (scheduler+trigger) and run.viewer (trigger) to job ${JOB}."
else
  for SA in "$SCHEDULER_SA" "$TRIGGER_SA"; do
    gcloud projects add-iam-policy-binding "$PROJECT" \
      --member="serviceAccount:${SA}" --role="roles/run.invoker" --condition=None >/dev/null
  done
  gcloud projects add-iam-policy-binding "$PROJECT" \
    --member="serviceAccount:${TRIGGER_SA}" --role="roles/run.viewer" --condition=None >/dev/null
  echo "  job not deployed yet — granted PROJECT-level run.invoker/viewer (re-run after"
  echo "  deploy to scope to the job). deploy.yml re-runs this script post-deploy."
fi

echo "[7/7] done."
cat <<EOF

== Runtime IAM ready ==
  Collector SA : ${COLLECTOR_SA}
                 + bigquery.dataEditor, bigquery.jobUser, pubsub.publisher(${TOPIC}),
                   secretAccessor(${CHAT_SECRET}) when present
                 + aegis.bucketAuditor on gs://${CENTRAL_BUCKET}, gs://${EVIDENCE_BUCKET}
                   (storage.buckets.get/getIamPolicy + objects.get/list — read-only)
                 + orgpolicy.policyViewer (CM-5 evidence)
                 (already had read viewers + write-once to the evidence bucket)
  Scheduler SA : ${SCHEDULER_SA} -> run.invoker (job-scoped)
  Trigger SA   : ${TRIGGER_SA} -> run.invoker + run.viewer (job-scoped)
EOF
