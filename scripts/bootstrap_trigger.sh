#!/usr/bin/env bash
# Idempotent: wire the EVENT-DRIVEN trigger (PRD §2). The CAI feed already publishes
# asset/config changes to the Pub/Sub topic (scripts/bootstrap_scheduler.sh); this
# connects that topic to the aegis-trigger Cloud Run SERVICE via a PUSH subscription,
# so a compliance-relevant change kicks a scoped collection run within seconds.
# Reviewed, allowlisted. No keys. Run AFTER deploy.yml has deployed the aegis-trigger
# service (it reads the service URL).
#
# Scale (20X): Pub/Sub is the durable buffer (retries + dead-letter); the service
# DEBOUNCES so a change storm collapses to a bounded run rate. See src/aegis/trigger.
#
# Usage: bash scripts/bootstrap_trigger.sh
set -euo pipefail

PROJECT="${AEGIS_PROJECT:-aegis-8472}"
REGION="${AEGIS_REGION:-europe-west1}"
FEED_TOPIC="${AEGIS_ASSET_FEED_TOPIC:-aegis-asset-feed}"
SERVICE="${AEGIS_TRIGGER_SERVICE:-aegis-trigger}"
SUBSCRIPTION="${AEGIS_TRIGGER_SUB:-aegis-asset-feed-sub}"
DLQ_TOPIC="${AEGIS_TRIGGER_DLQ:-aegis-asset-feed-dlq}"
MAX_DELIVERY="${AEGIS_TRIGGER_MAX_DELIVERY:-5}"
ACK_DEADLINE="${AEGIS_TRIGGER_ACK_DEADLINE:-60}"
# Dedicated push-auth identity: Pub/Sub mints an OIDC token AS this SA to call the
# (private) service; it holds run.invoker on the SERVICE only.
PUSH_SA_NAME="aegis-pubsub-invoker"
PUSH_SA="${PUSH_SA_NAME}@${PROJECT}.iam.gserviceaccount.com"
PROJECT_NUMBER="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')"
PUBSUB_AGENT="service-${PROJECT_NUMBER}@gcp-sa-pubsub.iam.gserviceaccount.com"

echo "[1/6] Resolve the aegis-trigger service URL (must be deployed first)..."
SERVICE_URL="$(gcloud run services describe "$SERVICE" --region "$REGION" --project "$PROJECT" \
  --format='value(status.url)' 2>/dev/null || true)"
if [[ -z "$SERVICE_URL" ]]; then
  echo "ERROR: service ${SERVICE} not found — deploy it (deploy.yml) before wiring the trigger." >&2
  exit 1
fi
echo "       ${SERVICE} -> ${SERVICE_URL}"

echo "[2/6] Push-auth SA + run.invoker on the ${SERVICE} service..."
gcloud iam service-accounts describe "$PUSH_SA" --project "$PROJECT" >/dev/null 2>&1 || \
  gcloud iam service-accounts create "$PUSH_SA_NAME" --project "$PROJECT" \
    --display-name "Aegis Pub/Sub push -> aegis-trigger invoker"
gcloud run services add-iam-policy-binding "$SERVICE" --region "$REGION" --project "$PROJECT" \
  --member="serviceAccount:${PUSH_SA}" --role="roles/run.invoker" >/dev/null

echo "[3/6] Allow the Pub/Sub service agent to mint OIDC tokens as the push-auth SA..."
# validate: required for authenticated push (Pub/Sub impersonates PUSH_SA to sign the token).
gcloud iam service-accounts add-iam-policy-binding "$PUSH_SA" --project "$PROJECT" \
  --member="serviceAccount:${PUBSUB_AGENT}" \
  --role="roles/iam.serviceAccountTokenCreator" >/dev/null

echo "[4/6] Dead-letter topic for poison messages..."
gcloud pubsub topics describe "$DLQ_TOPIC" --project "$PROJECT" >/dev/null 2>&1 || \
  gcloud pubsub topics create "$DLQ_TOPIC" --project "$PROJECT"

echo "[5/6] Push subscription ${SUBSCRIPTION} (${FEED_TOPIC} -> ${SERVICE})..."
COMMON_ARGS=(
  --project "$PROJECT"
  --push-endpoint="${SERVICE_URL}/"
  --push-auth-service-account="$PUSH_SA"
  --ack-deadline="$ACK_DEADLINE"
  --dead-letter-topic="$DLQ_TOPIC"
  --max-delivery-attempts="$MAX_DELIVERY"
)
if gcloud pubsub subscriptions describe "$SUBSCRIPTION" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud pubsub subscriptions modify "$SUBSCRIPTION" "${COMMON_ARGS[@]}" >/dev/null
  echo "  updated existing subscription."
else
  gcloud pubsub subscriptions create "$SUBSCRIPTION" --topic="$FEED_TOPIC" "${COMMON_ARGS[@]}"
fi

echo "[6/6] Pub/Sub service agent -> publish to DLQ + subscribe (for dead-lettering)..."
# validate: dead-lettering requires the Pub/Sub service agent to publish to the DLQ
# validate: topic and to subscribe to the source subscription.
gcloud pubsub topics add-iam-policy-binding "$DLQ_TOPIC" --project "$PROJECT" \
  --member="serviceAccount:${PUBSUB_AGENT}" --role="roles/pubsub.publisher" >/dev/null
gcloud pubsub subscriptions add-iam-policy-binding "$SUBSCRIPTION" --project "$PROJECT" \
  --member="serviceAccount:${PUBSUB_AGENT}" --role="roles/pubsub.subscriber" >/dev/null

cat <<EOF

== Event-driven trigger wired ==
  Feed topic     : ${FEED_TOPIC}
  Subscription   : ${SUBSCRIPTION} (push -> ${SERVICE_URL}/)
                   auth as ${PUSH_SA}; ack ${ACK_DEADLINE}s; DLQ ${DLQ_TOPIC} after ${MAX_DELIVERY} tries
  Service        : ${SERVICE} (runs as aegis-trigger SA; debounces; calls jobs.run scoped)
  Demo: change a backup/audit-log config -> CAI feed -> this sub -> scoped run -> Google Chat alert.
EOF
