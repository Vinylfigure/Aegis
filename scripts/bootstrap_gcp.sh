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
gcloud services enable \
  cloudasset.googleapis.com \
  run.googleapis.com \
  cloudscheduler.googleapis.com \
  pubsub.googleapis.com \
  sqladmin.googleapis.com \
  compute.googleapis.com \
  --project "$PROJECT"

echo "[2/5] Evidence bucket (versioned + 365d retention, UNLOCKED)..."
# ⚠️ Bucket Lock is ONE-WAY. This script never locks. The *locked* immutability
# demo runs on a throwaway short-retention bucket created live (PRD edge-case 2).
if ! gcloud storage buckets describe "gs://${BUCKET}" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud storage buckets create "gs://${BUCKET}" \
    --project "$PROJECT" --location "$REGION" \
    --uniform-bucket-level-access --public-access-prevention
fi
gcloud storage buckets update "gs://${BUCKET}" --versioning --project "$PROJECT"
gcloud storage buckets update "gs://${BUCKET}" --retention-period=365d --project "$PROJECT" || true

echo "[3/5] BigQuery index dataset (non-authoritative)..."
bq --project_id="$PROJECT" --location="$REGION" mk --dataset --force "${PROJECT}:${DATASET}" >/dev/null || true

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

echo "      dashboard → READ-ONLY: BQ navigation (query) + GCS evidence read (no write/delete)"
for ROLE in roles/bigquery.dataViewer roles/bigquery.jobUser; do
  gcloud projects add-iam-policy-binding "$PROJECT" \
    --member "serviceAccount:${DASHBOARD_EMAIL}" --role "$ROLE" --condition=None >/dev/null
done
gcloud storage buckets add-iam-policy-binding "gs://${BUCKET}" \
  --member "serviceAccount:${DASHBOARD_EMAIL}" --role roles/storage.objectViewer \
  --project "$PROJECT" >/dev/null

echo "== Bootstrap complete. Run 'bash scripts/verify_gcp.sh' to confirm. =="
