#!/usr/bin/env bash
# CP-9(2) pre-run sampled test restore harness for the Aegis demo.
#
# Flow:  latest successful backup of $SRC_INSTANCE
#          → restore into a THROWAWAY temp instance
#          → assert an integrity invariant (seeded-table row count, with fallback)
#          → emit a JSON restore record (stdout + file) for the evidence collector
#          → ALWAYS tear the temp instance down (trap EXIT).
#
# This is PRE-RUN, never depended on completing on-camera (PRD §11 edge-case 8:
# Cloud SQL restore takes minutes). It generates the load-bearing restore record;
# a live kickoff is optional and handled elsewhere.
#
# SoD / mutation note: like scripts/bootstrap_gcp.sh this is a reviewed, allowlisted
# script — it is the ONLY sanctioned path for the (transient) restore mutation. The
# Collector code stays strictly read-only (AGENTS.md rule 2); this harness is build/
# demo-time infra tooling, not collector code, and its output feeds the deterministic
# cp_9_2_restore verdict as a raw observation.
#
# CMEK caveat (Playbook §"Irreversible ops"): KMS key versions encrypting a locked/
# restored resource can't be destroyed until retention expires, which would block
# teardown. The throwaway instance therefore uses Google-managed keys (the default —
# we never pass --disk-encryption-key), so teardown is always unblocked.
#
# Usage: bash scripts/restore_harness.sh
set -euo pipefail

# --- Shared constants (MUST match scripts/bootstrap_gcp.sh) -------------------
PROJECT="${AEGIS_PROJECT:-aegis-8472}"
REGION="${AEGIS_REGION:-europe-west1}"
SRC_INSTANCE="${AEGIS_SQL_INSTANCE:-aegis-sql-demo}"
SQL_DB="${AEGIS_SQL_DB:-aegis}"
SEED_TABLE="${AEGIS_SEED_TABLE:-aegis_seed}"
SLA_SECONDS="${AEGIS_RESTORE_SLA_SECONDS:-1800}"   # 30 min restore SLA

RECORD_FILE="${AEGIS_RESTORE_RECORD:-/tmp/aegis_restore_record.json}"
# Where the DEPLOYED collector ingests the restore record from (CP-9(2)). The Cloud Run
# Job has no local /tmp, so the harness also uploads the emitted record here.
EVIDENCE_BUCKET="${AEGIS_EVIDENCE_BUCKET:-aegis-evidence-${PROJECT}}"
RESTORE_OBJECT="${AEGIS_RESTORE_OBJECT:-gs://${EVIDENCE_BUCKET}/_restore/latest.json}"

# Tier / db-version for the throwaway instance. Kept small (cheap, fast to create).
# Default to a small shared-core tier; override if the source uses a custom tier.
# validate: db-f1-micro is a legacy shared-core tier still accepted by Cloud SQL PG;
# validate: confirm against `gcloud sql tiers list` if instance creation is rejected.
TMP_TIER="${AEGIS_RESTORE_TMP_TIER:-db-f1-micro}"
# validate: keep DB_VERSION in sync with $SRC_INSTANCE; backup restore requires the
# validate: target instance to be the same database major version as the backup source.
DB_VERSION="${AEGIS_SQL_DB_VERSION:-POSTGRES_15}"

# Throwaway instance name. date/epoch comes from the shell at runtime — fine here.
TMP="aegis-restore-$(date +%s)"

# --- Mutable state captured into the final record ----------------------------
BACKUP_ID=""
RESTORE_STATUS="fail"          # "success" | "fail"
RESTORE_SUCCESS_BOOL="false"   # JSON bool
ROW_COUNT_MATCH="false"        # JSON bool
INVARIANT="runnable_db_present" # "row_count" | "runnable_db_present"
ELAPSED=0
ELAPSED_WITHIN_SLA="false"
SRC_COUNT=""
TMP_COUNT=""

# ISO-8601 UTC timestamp helper.
iso_now() { date -u +%Y-%m-%dT%H:%M:%SZ; }

# --- JSON record emitter -----------------------------------------------------
# Emits the cp_9_2_restore raw shape to stdout AND $RECORD_FILE. Pure string
# assembly (no jq dependency) so it runs in the teardown trap even on failure.
emit_record() {
  local collected_at
  collected_at="$(iso_now)"
  # Backup id may be empty if discovery failed; emit null in that case.
  local backup_json="null"
  [[ -n "$BACKUP_ID" ]] && backup_json="\"${BACKUP_ID}\""

  local json
  json=$(cat <<EOF
{
  "restore": "${RESTORE_STATUS}",
  "restore_success": ${RESTORE_SUCCESS_BOOL},
  "row_count_match": ${ROW_COUNT_MATCH},
  "elapsed_seconds": ${ELAPSED},
  "elapsed_within_sla": ${ELAPSED_WITHIN_SLA},
  "sla_seconds": ${SLA_SECONDS},
  "invariant": "${INVARIANT}",
  "backup_id": ${backup_json},
  "src_instance": "${SRC_INSTANCE}",
  "tmp_instance": "${TMP}",
  "collected_at": "${collected_at}"
}
EOF
)
  printf '%s\n' "$json"
  # Best-effort persist; never let a write failure mask the real exit status.
  printf '%s\n' "$json" > "$RECORD_FILE" 2>/dev/null \
    || echo "WARN: could not write record to ${RECORD_FILE}" >&2
  # Upload to the evidence bucket so the deployed collector can ingest it (CP-9(2)).
  # Best-effort: a failed upload must not mask the restore's real exit status. This is
  # the only write to the evidence bucket from the harness — a single object under
  # _restore/, NOT an evidence record (those are written write-once by the collector SA).
  if [[ -s "$RECORD_FILE" ]]; then
    gcloud storage cp "$RECORD_FILE" "$RESTORE_OBJECT" --project "$PROJECT" >/dev/null 2>&1 \
      && echo "[record] uploaded to ${RESTORE_OBJECT}" >&2 \
      || echo "WARN: could not upload record to ${RESTORE_OBJECT}" >&2
  fi
}

# --- Teardown (ALWAYS) -------------------------------------------------------
# Runs on every exit path (success, set -e failure, signal). Deletes the
# throwaway instance, then emits the record so a record always exists even if the
# restore blew up partway. Idempotent: delete of a non-existent instance is tolerated.
teardown() {
  local rc=$?
  set +e  # never let teardown itself abort under -e

  # Tear down the temp instance. A still-running operation (e.g. RESTORE_VOLUME) LOCKS the
  # delete, so retry rather than masking the failure — otherwise a billed instance leaks.
  echo "[teardown] deleting throwaway instance ${TMP}..." >&2
  if gcloud sql instances describe "$TMP" --project "$PROJECT" >/dev/null 2>&1; then
    for _ in 1 2 3 4 5 6 7 8; do
      gcloud sql instances delete "$TMP" --project "$PROJECT" --quiet >/dev/null 2>&1 && break
      sleep 20
    done
    if gcloud sql instances describe "$TMP" --project "$PROJECT" >/dev/null 2>&1; then
      echo "[teardown] WARNING: ${TMP} STILL PRESENT — delete manually to stop cost." >&2
    else
      echo "[teardown] ${TMP} deleted." >&2
    fi
  else
    echo "[teardown] ${TMP} not present." >&2
  fi

  emit_record
  # Preserve the original exit code so the coordinator sees real failures, but the
  # record itself carries the success/fail verdict regardless.
  exit "$rc"
}
trap teardown EXIT

# ============================================================================
# 1. Pick the latest SUCCESSFUL backup of the source instance.
# ============================================================================
echo "[1/4] Finding latest successful backup of ${SRC_INSTANCE}..." >&2
# validate: `--sort-by=~windowStartTime` (descending) + `--filter` on status are
# validate: supported on `gcloud sql backups list`; status enum is SUCCESSFUL.
BACKUP_ID="$(
  gcloud sql backups list \
    --instance="$SRC_INSTANCE" \
    --project="$PROJECT" \
    --filter="status=SUCCESSFUL" \
    --sort-by=~windowStartTime \
    --limit=1 \
    --format='value(id)'
)"
if [[ -z "$BACKUP_ID" ]]; then
  echo "ERROR: no successful backup found for ${SRC_INSTANCE}." >&2
  exit 1   # trap emits restore:"fail"
fi
echo "       using backup id ${BACKUP_ID}" >&2

# ============================================================================
# 2. Create a small THROWAWAY temp instance, then restore the backup INTO it.
#    (Cloud SQL restore-backup restores into an EXISTING instance, so it must
#     be created first; Google-managed keys by default — see CMEK caveat above.)
# ============================================================================
echo "[2/4] Creating throwaway instance ${TMP} (${DB_VERSION}, ${TMP_TIER}, ${REGION})..." >&2
# validate: `gcloud sql instances create` flags --database-version/--tier/--region.
gcloud sql instances create "$TMP" \
  --project="$PROJECT" \
  --database-version="$DB_VERSION" \
  --tier="$TMP_TIER" \
  --region="$REGION" \
  --no-backup \
  --quiet

echo "[3/4] Restoring backup ${BACKUP_ID} into ${TMP} (timing)..." >&2
START_EPOCH="$(date +%s)"
# validate: against `gcloud sql backups restore --help` — the documented flags are
# validate:   gcloud sql backups restore BACKUP_ID
# validate:     --restore-instance=TARGET   (instance the backup is restored INTO)
# validate:     --backup-instance=SOURCE    (instance the backup BELONGS to)
# validate: BACKUP_ID is the positional arg. Older syntax used --backup-id; current
# validate: gcloud takes it positionally. Confirm before the coordinator runs this.
# Kick the restore ASYNC and wait on the operation explicitly. Cloud SQL restores
# routinely exceed gcloud's DEFAULT client-side wait, which aborts with "taking longer
# than expected" (a FALSE failure) and leaves the temp instance dangling. --async +
# `operations wait --timeout=SLA` waits the right amount and lets us read the true status.
OP_ID="$(gcloud sql backups restore "$BACKUP_ID" \
  --project="$PROJECT" --restore-instance="$TMP" --backup-instance="$SRC_INSTANCE" \
  --async --quiet --format='value(name)')" || OP_ID=""
if [ -n "$OP_ID" ]; then
  gcloud sql operations wait "$OP_ID" --project="$PROJECT" --timeout="$SLA_SECONDS" \
    >/dev/null 2>&1 || true
  OP_STATUS="$(gcloud sql operations describe "$OP_ID" --project="$PROJECT" \
    --format='value(status)' 2>/dev/null || echo UNKNOWN)"
else
  OP_STATUS="SUBMIT_FAILED"
fi
END_EPOCH="$(date +%s)"
ELAPSED=$(( END_EPOCH - START_EPOCH ))

# The restore succeeded only if the operation actually reached DONE.
if [ "$OP_STATUS" = "DONE" ]; then
  RESTORE_STATUS="success"
  RESTORE_SUCCESS_BOOL="true"
else
  echo "[restore] operation did not complete (status=${OP_STATUS}, op=${OP_ID:-none})" >&2
  RESTORE_STATUS="fail"
  RESTORE_SUCCESS_BOOL="false"
fi
if (( ELAPSED <= SLA_SECONDS )); then
  ELAPSED_WITHIN_SLA="true"
fi
echo "       restore completed in ${ELAPSED}s (SLA ${SLA_SECONDS}s)." >&2

# ============================================================================
# 4. Integrity invariant.
#    PRIMARY  : row count of the seeded table in restored == source.
#    FALLBACK : restored instance is RUNNABLE and $SQL_DB database is present.
#    Record WHICH invariant actually decided the verdict.
# ============================================================================
echo "[4/4] Checking integrity invariant..." >&2

# Helper: run a single-value SQL query via `gcloud sql connect` + psql, non-interactively.
# Returns the trimmed scalar on stdout, or non-zero if it could not run.
# validate: `gcloud sql connect` shells out to a local psql and temporarily allowlists
# validate: the client IP; it can be flaky (needs psql installed + egress). Hence the
# validate: fallback below. PGPASSWORD is read from env if the demo sets a postgres pw.
sql_scalar() {
  local instance="$1" db="$2" query="$3"
  command -v psql >/dev/null 2>&1 || return 3   # no psql → force fallback
  # -t tuples-only, -A unaligned → bare scalar; pipe the query to psql via connect.
  printf '%s\n' "$query" | gcloud sql connect "$instance" \
      --project="$PROJECT" \
      --user=postgres \
      --database="$db" \
      --quiet 2>/dev/null \
    | tr -d '[:space:]'
}

ROW_CHECK_RAN="false"
SRC_COUNT="$(sql_scalar "$SRC_INSTANCE" "$SQL_DB" "SELECT count(*) FROM ${SEED_TABLE};" || true)"
TMP_COUNT="$(sql_scalar "$TMP"          "$SQL_DB" "SELECT count(*) FROM ${SEED_TABLE};" || true)"

if [[ "$SRC_COUNT" =~ ^[0-9]+$ && "$TMP_COUNT" =~ ^[0-9]+$ ]]; then
  ROW_CHECK_RAN="true"
  INVARIANT="row_count"
  if [[ "$SRC_COUNT" == "$TMP_COUNT" ]]; then
    ROW_COUNT_MATCH="true"
    echo "       row_count invariant PASS: src=${SRC_COUNT} tmp=${TMP_COUNT}." >&2
  else
    ROW_COUNT_MATCH="false"
    RESTORE_STATUS="fail"          # integrity failed → overall fail per matrix verdict
    RESTORE_SUCCESS_BOOL="false"
    echo "       row_count invariant FAIL: src=${SRC_COUNT} tmp=${TMP_COUNT}." >&2
  fi
fi

if [[ "$ROW_CHECK_RAN" != "true" ]]; then
  # FALLBACK invariant: assert RUNNABLE + target database present.
  INVARIANT="runnable_db_present"
  echo "       row_count check unavailable — using runnable_db_present fallback." >&2

  # validate: `gcloud sql instances describe --format='value(state)'` → RUNNABLE.
  STATE="$(
    gcloud sql instances describe "$TMP" --project="$PROJECT" \
      --format='value(state)' 2>/dev/null || true
  )"
  # validate: `gcloud sql databases list --instance=... --format='value(name)'`.
  DB_PRESENT="$(
    gcloud sql databases list --instance="$TMP" --project="$PROJECT" \
      --filter="name=${SQL_DB}" --format='value(name)' 2>/dev/null || true
  )"

  if [[ "$STATE" == "RUNNABLE" && "$DB_PRESENT" == "$SQL_DB" ]]; then
    ROW_COUNT_MATCH="false"   # row count was not the invariant used
    echo "       fallback invariant PASS: state=RUNNABLE db=${SQL_DB} present." >&2
  else
    RESTORE_STATUS="fail"
    RESTORE_SUCCESS_BOOL="false"
    echo "       fallback invariant FAIL: state=${STATE:-?} db_present=${DB_PRESENT:-no}." >&2
  fi
fi

# Normal completion → trap teardown runs, deletes $TMP, and emits the record.
echo "Restore harness complete (record on teardown)." >&2
