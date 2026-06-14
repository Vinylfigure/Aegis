#!/usr/bin/env bash
# Read-only GCP health check. Safe to run anytime; mutates nothing.
# Usage: bash scripts/verify_gcp.sh
set -euo pipefail

PROJECT="${AEGIS_PROJECT:-aegis-8472}"

echo "== Active account =="
gcloud config get-value account 2>/dev/null

echo "== Project =="
gcloud projects describe "$PROJECT" --format="value(projectId,lifecycleState)"

echo "== Enabled APIs =="
gcloud services list --enabled --project "$PROJECT" --format="value(config.name)"

echo "== Buckets =="
gcloud storage buckets list --project "$PROJECT" --format="value(name)" 2>/dev/null || echo "(none)"

echo "== BigQuery datasets =="
bq --project_id="$PROJECT" ls 2>/dev/null || echo "(none)"

echo "== Pub/Sub topics =="
gcloud pubsub topics list --project "$PROJECT" --format="value(name)" 2>/dev/null || echo "(none)"

echo "== Service accounts =="
gcloud iam service-accounts list --project "$PROJECT" --format="value(email)" 2>/dev/null || echo "(none)"

echo "== OK: connection verified =="
