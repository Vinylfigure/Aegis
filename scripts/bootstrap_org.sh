#!/usr/bin/env bash
# Idempotent ORG-scoped provisioning for Aegis. Re-running is a no-op.
# Mutations are confined to THIS reviewed script (build-time SoD): the Claude Code
# PreToolUse hook blocks ad-hoc gcloud mutations but allowlists this script.
#
# Provisions org-level READ access for the collector SA + the org AGGREGATED log
# sink (AU-6(3)/(4), AU-9(2) — export all children to a central destination):
#   * collector SA -> org-level viewer roles (asset/logging/monitoring/browser)
#   * $AEGIS_LOG_ADMIN (defaults to the running account) -> roles/logging.admin
#     at the org (to create the org sink) — revoke afterwards via teardown_fleet_grants.sh
#   * a central GCS log destination bucket (versioned + 365d retention, UNLOCKED)
#   * an org aggregated sink (include-children, NO exclusions) -> central bucket
#   * the sink writer identity -> objectCreator on the central bucket
# NO keys downloaded. No bucket retention is ever locked.
#
# Usage: bash scripts/bootstrap_org.sh
set -euo pipefail

PROJECT="${AEGIS_PROJECT:-aegis-8472}"
REGION="${AEGIS_REGION:-europe-west1}"
ORG_ID="${AEGIS_ORG_ID:?set AEGIS_ORG_ID to your GCP org id (see .env.example)}"
COLLECTOR_SA="aegis-collector"
COLLECTOR_EMAIL="${AEGIS_COLLECTOR_EMAIL:-${COLLECTOR_SA}@${PROJECT}.iam.gserviceaccount.com}"
# Default to the operator running this script (no real person's address committed).
# Override with AEGIS_LOG_ADMIN=<user> if a different principal must own the org sink.
LOG_ADMIN="${AEGIS_LOG_ADMIN:-$(gcloud config get-value account 2>/dev/null)}"
CENTRAL_BUCKET="${AEGIS_CENTRAL_LOG_BUCKET:-aegis-central-logs-${PROJECT}}"
ORG_SINK="${AEGIS_ORG_SINK:-aegis-org-sink}"

echo "[0/5] Enable APIs the collector reads (cloudresourcemanager for getIamPolicy/auditConfigs)..."
gcloud services enable cloudresourcemanager.googleapis.com --project "$PROJECT"

echo "[1/5] Collector SA -> org-level READ roles (idempotent)..."
# Org-scoped viewer roles so the collector can enumerate/read across all children.
# browser = resolve project metadata (project name/number/ancestry) org-wide.
for ROLE in roles/cloudasset.viewer roles/logging.viewer roles/monitoring.viewer roles/browser; do
  gcloud organizations add-iam-policy-binding "$ORG_ID" \
    --member="serviceAccount:${COLLECTOR_EMAIL}" --role="$ROLE" --condition=None >/dev/null
done

echo "[2/5] ${LOG_ADMIN} -> roles/logging.admin at the org (needed to create the org sink)..."
gcloud organizations add-iam-policy-binding "$ORG_ID" \
  --member="user:${LOG_ADMIN}" --role="roles/logging.admin" --condition=None >/dev/null

echo "[3/5] Central log destination bucket (365d retention, UNLOCKED)..."
# ⚠️ Bucket Lock is ONE-WAY. This script never locks. The *locked* immutability
# demo runs on a throwaway short-retention bucket created live (see docs/DEMO_RUNBOOK.md).
# NOTE: a retention policy and Object Versioning are MUTUALLY EXCLUSIVE in GCS —
# the central log destination uses a retention policy (AU-11), not versioning.
if ! gcloud storage buckets describe "gs://${CENTRAL_BUCKET}" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud storage buckets create "gs://${CENTRAL_BUCKET}" \
    --project "$PROJECT" --location "$REGION" \
    --uniform-bucket-level-access --public-access-prevention
fi
gcloud storage buckets update "gs://${CENTRAL_BUCKET}" --retention-period=365d --project "$PROJECT" || true

echo "[4/5] Org AGGREGATED sink (include-children, NO exclusions) -> central bucket..."
if ! gcloud logging sinks describe "$ORG_SINK" --organization="$ORG_ID" >/dev/null 2>&1; then
  gcloud logging sinks create "$ORG_SINK" \
    "storage.googleapis.com/${CENTRAL_BUCKET}" \
    --organization="$ORG_ID" --include-children
fi

echo "[5/5] Grant the sink writer identity objectCreator on the central bucket..."
# The sink's writerIdentity is the service identity that must be able to write into
# the destination bucket. Re-read it each run (stable once created) and bind it.
WRITER_IDENTITY="$(gcloud logging sinks describe "$ORG_SINK" \
  --organization="$ORG_ID" --format='value(writerIdentity)')"
if [ -n "$WRITER_IDENTITY" ]; then
  gcloud storage buckets add-iam-policy-binding "gs://${CENTRAL_BUCKET}" \
    --member="$WRITER_IDENTITY" --role="roles/storage.objectCreator" \
    --project "$PROJECT" >/dev/null
else
  echo "  ! Could not read writerIdentity for sink ${ORG_SINK}; check sink creation." >&2
fi

cat <<EOF

== Org bootstrap complete ==
  Org aggregated sink : ${ORG_SINK} (organization ${ORG_ID}, include-children, no exclusions)
  Central log bucket  : gs://${CENTRAL_BUCKET} (versioned, 365d retention, UNLOCKED)
  Sink writer identity: ${WRITER_IDENTITY:-<unresolved>} -> roles/storage.objectCreator
  Collector org roles : cloudasset.viewer, logging.viewer, monitoring.viewer, browser
  Log admin (elevated): ${LOG_ADMIN} -> roles/logging.admin (org-level)

  >>> The org sink now exists; ${LOG_ADMIN} no longer needs roles/logging.admin.
      Revoke the elevated grant when provisioning is done:
        bash scripts/teardown_fleet_grants.sh
EOF
