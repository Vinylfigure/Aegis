#!/usr/bin/env bash
# Idempotent provisioning for the Aegis demo project. Re-running is a no-op.
# Mutations are confined to THIS reviewed script (build-time SoD): the Claude Code
# PreToolUse hook blocks ad-hoc gcloud mutations but allows this allowlisted script.
#
# Provisions: 6 missing APIs, a versioned evidence bucket (retention set, NOT
# locked), a BigQuery index dataset, a Pub/Sub topic, and three SoD service accounts
# (collector = read-only + write-once; admin = lock authority; dashboard = read-only
# BQ navigation + GCS evidence read). NO keys downloaded.
#
# Usage: bash scripts/bootstrap_gcp.sh
set -euo pipefail

PROJECT="${AEGIS_PROJECT:-aegis-8472}"
REGION="${AEGIS_REGION:-europe-west1}"
BUCKET="${AEGIS_EVIDENCE_BUCKET:-aegis-evidence-${PROJECT}}"
DATASET="${AEGIS_DATASET:-aegis_evidence}"
TOPIC="${AEGIS_TOPIC:-aegis-runs}"
COLLECTOR_SA="aegis-collector"
ADMIN_SA="aegis-admin"
DASHBOARD_SA="aegis-dashboard"
COLLECTOR_EMAIL="${COLLECTOR_SA}@${PROJECT}.iam.gserviceaccount.com"
ADMIN_EMAIL="${ADMIN_SA}@${PROJECT}.iam.gserviceaccount.com"
DASHBOARD_EMAIL="${DASHBOARD_SA}@${PROJECT}.iam.gserviceaccount.com"

echo "[1/5] Enabling required APIs (idempotent)..."
# Resilient: if the invoking account lacks serviceusage (or the APIs are already enabled),
# don't abort under `set -e` — the IAM grants below (which need projects.setIamPolicy) must
# still run. Re-run under a project-admin account if APIs actually need enabling.
gcloud services enable \
  cloudasset.googleapis.com \
  run.googleapis.com \
  cloudscheduler.googleapis.com \
  pubsub.googleapis.com \
  sqladmin.googleapis.com \
  compute.googleapis.com \
  cloudresourcemanager.googleapis.com \
  logging.googleapis.com \
  --project "$PROJECT" || echo "  ! skip API enable (already enabled or no serviceusage perm)"

echo "[2/5] Evidence bucket (versioned + 365d retention, UNLOCKED)..."
# ⚠️ Bucket Lock is ONE-WAY. This script never locks. The *locked* immutability
# demo runs on a throwaway short-retention bucket created live (PRD edge-case 2).
# Resilient (|| true) so a partial-privilege admin still reaches the IAM grants below; the
# bucket already exists in the live project, so create is a no-op there.
if ! gcloud storage buckets describe "gs://${BUCKET}" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud storage buckets create "gs://${BUCKET}" \
    --project "$PROJECT" --location "$REGION" \
    --uniform-bucket-level-access --public-access-prevention || echo "  ! skip bucket create"
fi
gcloud storage buckets update "gs://${BUCKET}" --versioning --project "$PROJECT" || true
gcloud storage buckets update "gs://${BUCKET}" --retention-period=365d --project "$PROJECT" || true

echo "[3/5] BigQuery index dataset + evidence table (non-authoritative)..."
bq --project_id="$PROJECT" --location="$REGION" mk --dataset --force "${PROJECT}:${DATASET}" >/dev/null || true
# Flat navigation schema (verdicts are NEVER served from BQ — store.py is authoritative).
# Idempotent: mk fails if the table exists (|| true); the ALTER then migrates an existing
# table by ADDing resource_type if missing (additive → existing dashboard SELECTs unaffected).
EVID_SCHEMA="run_id:STRING,control_id:STRING,project:STRING,region:STRING,resource_type:STRING,resource_id:STRING,collected_at:STRING,assessment:STRING,record_hash:STRING"
bq --project_id="$PROJECT" mk --table "${PROJECT}:${DATASET}.evidence" "$EVID_SCHEMA" >/dev/null 2>&1 || true
bq --project_id="$PROJECT" query --use_legacy_sql=false \
  "ALTER TABLE \`${PROJECT}.${DATASET}.evidence\` ADD COLUMN IF NOT EXISTS resource_type STRING" \
  >/dev/null 2>&1 || true

echo "[4/5] Pub/Sub topic for run digests + alert fan-out..."
gcloud pubsub topics describe "$TOPIC" --project "$PROJECT" >/dev/null 2>&1 || \
  gcloud pubsub topics create "$TOPIC" --project "$PROJECT"

echo "[5/5] Service accounts (SoD — no key JSON downloaded; use WIF/attached SA)..."
for SA in "$COLLECTOR_SA" "$ADMIN_SA" "$DASHBOARD_SA"; do
  gcloud iam service-accounts describe "${SA}@${PROJECT}.iam.gserviceaccount.com" \
    --project "$PROJECT" >/dev/null 2>&1 || \
    gcloud iam service-accounts create "$SA" --project "$PROJECT" --display-name "Aegis ${SA}"
done

echo "      collector → read-only viewer roles (project-scoped here; org-scoped in prod)"
for ROLE in roles/cloudasset.viewer roles/logging.viewer roles/cloudsql.viewer \
            roles/monitoring.viewer roles/compute.viewer; do
  gcloud projects add-iam-policy-binding "$PROJECT" \
    --member "serviceAccount:${COLLECTOR_EMAIL}" --role "$ROLE" --condition=None >/dev/null
done

echo "      collector → WRITE-ONCE to the evidence bucket (create only, no delete/overwrite)"
gcloud storage buckets add-iam-policy-binding "gs://${BUCKET}" \
  --member "serviceAccount:${COLLECTOR_EMAIL}" --role roles/storage.objectCreator \
  --project "$PROJECT" >/dev/null

echo "      admin → owns the bucket/lock (collector cannot weaken its own store)"
gcloud storage buckets add-iam-policy-binding "gs://${BUCKET}" \
  --member "serviceAccount:${ADMIN_EMAIL}" --role roles/storage.admin \
  --project "$PROJECT" >/dev/null

echo "      dashboard → READ-ONLY: BQ nav + GCS evidence + audit-log viewer + project metadata"
# logging.viewer → read Admin Activity logs (who changed a resource, when) for the audit trail.
# resourcemanager.viewer → resolve a project number to its display name. Both read-only.
for ROLE in roles/bigquery.dataViewer roles/bigquery.jobUser roles/logging.viewer \
            roles/resourcemanager.viewer; do
  gcloud projects add-iam-policy-binding "$PROJECT" \
    --member "serviceAccount:${DASHBOARD_EMAIL}" --role "$ROLE" --condition=None >/dev/null || \
    echo "  ! WARN: could not grant ${ROLE} to dashboard SA (needs projects.setIamPolicy / admin)"
done
# Least-privilege custom role: the dashboard reads evidence OBJECTS (objects.get) and the
# bucket WORM posture (buckets.get for retention/lock) — NOT objects.list/create/delete.
# roles/storage.objectViewer alone lacks storage.buckets.get → the WORM-posture panel 403s.
DASH_ROLE_ID="aegisDashboardReader"
DASH_PERMS="storage.buckets.get,storage.objects.get"
if gcloud iam roles describe "$DASH_ROLE_ID" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud iam roles update "$DASH_ROLE_ID" --project "$PROJECT" \
    --permissions="$DASH_PERMS" --stage=GA >/dev/null
else
  gcloud iam roles create "$DASH_ROLE_ID" --project "$PROJECT" \
    --title="aegis.dashboardReader" --stage=GA \
    --description="Read-only evidence-object + bucket-posture read for the Aegis dashboard" \
    --permissions="$DASH_PERMS" >/dev/null
fi
gcloud storage buckets add-iam-policy-binding "gs://${BUCKET}" \
  --member "serviceAccount:${DASHBOARD_EMAIL}" \
  --role "projects/${PROJECT}/roles/${DASH_ROLE_ID}" \
  --project "$PROJECT" >/dev/null

echo "== Bootstrap complete. Run 'bash scripts/verify_gcp.sh' to confirm. =="
