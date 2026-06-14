#!/usr/bin/env bash
# ONE-WAY: lock the retention policy on the Aegis WORM evidence bucket (AU-9(3)).
#
# The evidence bucket is the canonical immutable store (PRD §3, store.py). Locking its
# already-set 365-day retention policy makes that policy permanent — objects cannot be
# edited/deleted before they meet retention, and the policy can no longer be shortened or
# removed. This is what turns AU-9(3) (integrity of audit info) into a real PASS: the
# collector re-performs each record's SHA-256 AND the store is provably immutable.
#
# IRREVERSIBLE (cloud.google.com/storage/docs/bucket-lock):
#   * the locked retention policy can never be shortened or removed (only increased);
#   * the bucket cannot be deleted until every object has met the 365-day retention;
#   * locking applies a LIEN on projects.delete — removable by an org owner before teardown.
# Cost is negligible (GCS bills per byte; evidence records are tiny JSON).
#
# SoD / mutation note: like scripts/bootstrap_gcp.sh this is a reviewed, allowlisted script —
# the only sanctioned path for this mutation. The collector SA stays write-once + read; a
# SEPARATE admin identity (this script, run by the org owner) owns the lock, so the collector
# can never weaken its own evidence store.
#
# The CENTRAL log bucket is deliberately left UNLOCKED — AU-11 stays the honest
# "365d but not immutable" FAIL.
#
# Idempotent: a no-op if the policy is already locked. Requires REQUIRE_RETENTION ≤ the
# bucket's current retention period (we never shorten).
#
# Usage: bash scripts/lock_evidence_bucket.sh
set -euo pipefail

PROJECT="${AEGIS_PROJECT:-aegis-8472}"
EVIDENCE_BUCKET="${AEGIS_EVIDENCE_BUCKET:-aegis-evidence-${PROJECT}}"
BUCKET_URI="gs://${EVIDENCE_BUCKET}"

echo "[1/3] Inspecting retention policy on ${BUCKET_URI}..."
RETENTION="$(gcloud storage buckets describe "$BUCKET_URI" \
  --format='value(retention_policy.retentionPeriod)' 2>/dev/null || true)"
IS_LOCKED="$(gcloud storage buckets describe "$BUCKET_URI" \
  --format='value(retention_policy.isLocked)' 2>/dev/null || true)"

if [[ -z "$RETENTION" || "$RETENTION" == "0" ]]; then
  echo "ERROR: ${BUCKET_URI} has no retention policy to lock. Set one first (bootstrap_gcp.sh)." >&2
  exit 1
fi
echo "       retention=${RETENTION}s  isLocked=${IS_LOCKED:-False}"

if [[ "$IS_LOCKED" == "True" ]]; then
  echo "[2/3] Already locked — nothing to do (idempotent)."
  echo "[3/3] Done."
  exit 0
fi

cat >&2 <<EOF

  !! ONE-WAY ACTION !! Locking the retention policy on ${BUCKET_URI}.
     After this, the ${RETENTION}s (~$(( RETENTION / 86400 ))d) retention can NEVER be
     shortened or removed, objects can't be deleted before they meet retention, and a
     project-deletion lien is applied (removable by an org owner). Proceeding in 5s...

EOF
sleep 5

echo "[2/3] Locking retention policy (irreversible)..."
# --lock-retention-period locks the CURRENT policy. gcloud's lock confirmation reads stdin
# and (unlike --quiet on most commands) is NOT suppressed by -q in a non-interactive shell —
# an empty stdin defaults to ABORT. Feed an explicit 'Y' so the reviewed script completes.
printf 'Y\n' | gcloud storage buckets update "$BUCKET_URI" --lock-retention-period

echo "[3/3] Verifying lock..."
NOW_LOCKED="$(gcloud storage buckets describe "$BUCKET_URI" \
  --format='value(retention_policy.isLocked)' 2>/dev/null || true)"
if [[ "$NOW_LOCKED" == "True" ]]; then
  echo "== Evidence bucket ${BUCKET_URI} retention policy is now LOCKED (AU-9(3) immutability). =="
else
  echo "ERROR: lock not confirmed (isLocked=${NOW_LOCKED:-?})." >&2
  exit 1
fi
