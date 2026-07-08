#!/usr/bin/env bash
# Idempotent provisioning of the audited "Crypto Widget" TARGET resources that give
# Collector 1 (Audit Logging & Retention Integrity) real PASS/FAIL subjects.
# Mutations are confined to THIS reviewed script (build-time SoD): the Claude Code
# PreToolUse hook blocks ad-hoc gcloud mutations but allowlists this script.
#
# Provisions (NO Cloud SQL here — that is Phase D):
#   * Data Access audit configs (ADMIN_READ/DATA_READ/DATA_WRITE) for allServices
#     on project aegis-8472 (AU-2 / AU-12) via read-modify-write of the IAM policy
#   * a second-region GCS bucket (us-central1) for project×region completeness
#   * a secondary log-archive GCS bucket with only 90-day retention — a deliberately
#     under-retained AU-11 demo TARGET (<365-day policy floor → deterministic FAIL)
#   * Cloud Monitoring log-based metrics + alert policies for the high-risk-change
#     detection set (SI-4/CA-7/AU-6(5)) and the logging-failure alert (AU-5(2))
# NO keys downloaded. No bucket retention is ever locked.
#
# Usage: bash scripts/bootstrap_targets.sh
set -euo pipefail

PROJECT="${AEGIS_PROJECT:-aegis-8472}"
REGION="${AEGIS_REGION:-europe-west1}"
REGION2="${AEGIS_REGION2:-us-central1}"
REGION2_BUCKET="${AEGIS_REGION2_BUCKET:-aegis-region2-${PROJECT}}"
LOGARCHIVE_BUCKET="${AEGIS_LOGARCHIVE_BUCKET:-aegis-logarchive-${PROJECT}}"
EVIDENCE_BUCKET="${AEGIS_EVIDENCE_BUCKET:-aegis-evidence-${PROJECT}}"
TMPDIR_POLICY="${TMPDIR:-/tmp}"

if ! command -v jq >/dev/null 2>&1; then
  echo "ERROR: jq is required for the audit-config read-modify-write step." >&2
  echo "       Install jq (e.g. 'brew install jq' / 'apt-get install jq') and re-run." >&2
  exit 1
fi

# ---------------------------------------------------------------------------
# Demo test principal: a NAMED, non-privileged service account used ONLY as the
# subject of the au2_exempt + au94_iam demo beats (added as an exemptedMember /
# given a broad bucket read so the verdict visibly flips). It is NEVER granted any
# real privilege and exists only so demo_mutate.sh has a concrete principal to name.
TEST_SA_ID="${AEGIS_DEMO_TEST_SA_ID:-aegis-demo-tester}"
TEST_SA_EMAIL="${TEST_SA_ID}@${PROJECT}.iam.gserviceaccount.com"
echo "[0/3] Demo test principal ${TEST_SA_EMAIL} (idempotent)..."
if gcloud iam service-accounts describe "$TEST_SA_EMAIL" --project "$PROJECT" >/dev/null 2>&1; then
  echo "      ${TEST_SA_EMAIL} already exists — skipping create."
else
  gcloud iam service-accounts create "$TEST_SA_ID" --project "$PROJECT" \
    --display-name="Aegis demo test principal (au2_exempt + au94_iam beats)"
  echo "      created ${TEST_SA_EMAIL}."
fi

# ---------------------------------------------------------------------------
echo "[1/3] Data Access audit configs (ADMIN_READ/DATA_READ/DATA_WRITE) for allServices..."
# AU-2/AU-12: enable Data Access logging for every service on the project. Done via
# the read-modify-write IAM policy pattern. Idempotent: we only set-iam-policy if the
# desired auditConfigs block is not already present (NO exemptedMembers).
POLICY_RAW="${TMPDIR_POLICY}/aegis-${PROJECT}-iam-policy.json"
POLICY_BAK="${TMPDIR_POLICY}/aegis-${PROJECT}-iam-policy.bak.json"
POLICY_NEW="${TMPDIR_POLICY}/aegis-${PROJECT}-iam-policy.new.json"

gcloud projects get-iam-policy "$PROJECT" --format=json > "$POLICY_RAW"
# Keep a one-time backup of the ORIGINAL policy (don't clobber it on re-runs).
[ -f "$POLICY_BAK" ] || cp "$POLICY_RAW" "$POLICY_BAK"

# Desired block: allServices with all three log types and NO exemptedMembers.
DESIRED_AC='{"service":"allServices","auditLogConfigs":[{"logType":"ADMIN_READ"},{"logType":"DATA_READ"},{"logType":"DATA_WRITE"}]}'

# Is an allServices auditConfig already present with exactly the three log types and
# no exemptedMembers? If so, this step is a no-op.
ALREADY_OK="$(jq --argjson want "$DESIRED_AC" '
  ([.auditConfigs // []][0]
    | map(select(.service == "allServices"))
    | map(select((.auditLogConfigs // [] | map(.logType) | sort)
                 == ($want.auditLogConfigs | map(.logType) | sort)))
    | map(select(any(.auditLogConfigs[]?; (.exemptedMembers // []) | length > 0) | not))
    | length) > 0
' "$POLICY_RAW")"

if [ "$ALREADY_OK" = "true" ]; then
  echo "  allServices audit config already present (no exemptions) — skipping."
else
  # Replace any existing allServices entry with the desired one; keep other services.
  jq --argjson want "$DESIRED_AC" '
    .auditConfigs = (((.auditConfigs // [])
      | map(select(.service != "allServices"))) + [$want])
  ' "$POLICY_RAW" > "$POLICY_NEW"
  gcloud projects set-iam-policy "$PROJECT" "$POLICY_NEW" >/dev/null
  echo "  allServices Data Access logging enabled (backup at ${POLICY_BAK})."
fi

# ---------------------------------------------------------------------------
echo "[2/3] Second-region resource (${REGION2}) for project×region completeness..."
# A tiny regioned GCS bucket is the cheapest resource CAI enumerates per-region.
if ! gcloud storage buckets describe "gs://${REGION2_BUCKET}" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud storage buckets create "gs://${REGION2_BUCKET}" \
    --project "$PROJECT" --location "$REGION2" \
    --uniform-bucket-level-access --public-access-prevention
fi

# Secondary log-archive bucket — a deliberately UNDER-RETAINED AU-11 demo target.
# Retention is set to 90 days (< the 365-day policy floor) and is NEVER locked, so
# Collector 1 evidences it AU-11 = FAIL ("retention 90d < 365d policy"). Retention and
# Object Versioning are mutually exclusive in GCS, so this bucket uses retention only.
echo "[*] Secondary log-archive bucket (under-retained AU-11 demo target)..."
if ! gcloud storage buckets describe "gs://${LOGARCHIVE_BUCKET}" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud storage buckets create "gs://${LOGARCHIVE_BUCKET}" \
    --project "$PROJECT" --location "$REGION" \
    --uniform-bucket-level-access --public-access-prevention
fi
gcloud storage buckets update "gs://${LOGARCHIVE_BUCKET}" --retention-period=90d --project "$PROJECT" || true

# ---------------------------------------------------------------------------
echo "[3/3] Cloud Monitoring — log-based metrics + alert policies (idempotent)..."
# Detective controls so Collector 1 has alert-config subjects: high-risk-change set
# (SI-4/CA-7/AU-6(5)) + the logging-failure alert (AU-5(2)). Filters below are
# illustrative and validated against the Cloud Logging audit-log schema docs.

# --- log-based metrics ------------------------------------------------------
# create_or_update helper: create the metric, fall back to update if it exists.
create_metric() {
  local name="$1" desc="$2" filter="$3"
  # validate: gcloud logging metrics create --help (flag spelling --description/--log-filter)
  gcloud logging metrics create "$name" \
    --project "$PROJECT" --description="$desc" --log-filter="$filter" >/dev/null 2>&1 || \
  gcloud logging metrics update "$name" \
    --project "$PROJECT" --description="$desc" --log-filter="$filter" >/dev/null
}

# (a) SetIamPolicy calls that change auditConfigs (audit-config tampering).
create_metric "aegis_auditconfig_changes" \
  "SetIamPolicy calls that modify auditConfigs (high-risk audit-config change)" \
  'protoPayload.methodName="SetIamPolicy" AND protoPayload.serviceData.policyDelta.auditConfigDeltas:*'

# (b) IAM permission changes on the evidence bucket (broadening access to evidence).
create_metric "aegis_evidence_bucket_iam_changes" \
  "IAM permission changes on the evidence bucket (access-grant detection)" \
  "protoPayload.methodName=\"storage.setIamPermissions\" AND resource.type=\"gcs_bucket\" AND resource.labels.bucket_name=\"${EVIDENCE_BUCKET}\""

# (c) Log sink deletions (export-pipeline tampering).
create_metric "aegis_sink_deletions" \
  "Logging sink deletions (export-pipeline tampering)" \
  'protoPayload.methodName="google.logging.v2.ConfigServiceV2.DeleteSink"'

# --- alert policies (notification-less; channels wired in a later phase) -----
# Idempotent: skip if a policy with the same displayName already exists.
PROJECT_ID_FULL="projects/${PROJECT}"

create_log_alert() {
  local display="$1" filter="$2"
  # Skip if a policy with this display name already exists.
  local existing
  existing="$(gcloud monitoring policies list --project "$PROJECT" \
    --filter="displayName=\"${display}\"" --format='value(name)' 2>/dev/null | head -n1)"
  if [ -n "$existing" ]; then
    echo "  alert policy '${display}' already exists — skipping."
    return 0
  fi

  # Log-match condition (conditionMatchedLog): fires directly when a matching log
  # entry appears — no metric/monitored-resource descriptor pairing required (which
  # is invalid for brand-new user log-based counter metrics). Requires an
  # alertStrategy.notificationRateLimit.
  local safe="${display//[^a-zA-Z0-9]/_}"
  local policy_file="${TMPDIR_POLICY}/aegis-alert-${safe}.json"
  local json_filter
  json_filter="$(printf '%s' "$filter" | jq -Rs .)"
  cat > "$policy_file" <<JSON
{
  "displayName": "${display}",
  "combiner": "OR",
  "conditions": [
    {
      "displayName": "${display} — log match",
      "conditionMatchedLog": { "filter": ${json_filter} }
    }
  ],
  "alertStrategy": { "notificationRateLimit": { "period": "300s" } }
}
JSON
  gcloud monitoring policies create --project "$PROJECT" \
    --policy-from-file="$policy_file" >/dev/null
  echo "  created alert policy '${display}'."
}

create_log_alert "Aegis — logging audit-config change detected" \
  'protoPayload.methodName="SetIamPolicy" AND protoPayload.serviceData.policyDelta.auditConfigDeltas:*'
create_log_alert "Aegis — logging evidence-bucket IAM change detected" \
  "protoPayload.methodName=\"storage.setIamPermissions\" AND resource.labels.bucket_name=\"${EVIDENCE_BUCKET}\""
create_log_alert "Aegis — logging sink deleted" \
  'protoPayload.methodName="google.logging.v2.ConfigServiceV2.DeleteSink"'

# Reference the central project id so shellcheck/readers see it is intentional.
: "${PROJECT_ID_FULL}"

cat <<EOF

== Target bootstrap complete ==
  Audit configs   : allServices ADMIN_READ/DATA_READ/DATA_WRITE on ${PROJECT} (no exemptions)
  Second region   : gs://${REGION2_BUCKET} (${REGION2}) for project×region completeness
  Log metrics     : aegis_auditconfig_changes, aegis_evidence_bucket_iam_changes, aegis_sink_deletions
  Alert policies  : audit-config change / evidence-bucket IAM change / sink deletion (notification-less)
  Policy backup   : ${POLICY_BAK}
EOF
