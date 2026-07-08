#!/usr/bin/env bash
# Aegis LIVE-ALERT DEMO driver — flip exactly ONE compliance verdict, then revert.
# Mutations are confined to THIS reviewed script (build-time SoD): the Claude Code
# PreToolUse hook blocks ad-hoc gcloud mutations but allowlists this script.
#
# Each `apply` makes a single, NAMED-PATTERN, reversible change to a demo resource.
# The org CAI feed -> aegis-trigger -> scoped collector run records the new verdict,
# `compute_transitions` emits a PASS->FAIL (or FAIL->UNKNOWN) transition, and
# `alert_transitions` POSTs it to Google Chat. `revert` restores the prior state.
#
# SAFETY (non-negotiable):
#   * NEVER uses allUsers / allAuthenticatedUsers — named test principals only.
#   * NEVER touches the real/locked central or evidence buckets — au11_retention
#     operates on a THROWAWAY bucket only.
#   * Reversible by design; each control's apply has a matching revert.
#
# DEPENDENCIES / ORDERING (so each beat starts from a known-good state):
#   * Alerts fire ONLY on a transition INTO FAIL/UNKNOWN. Do a baseline run so the
#     control reads PASS first, THEN apply. `revert` returns the verdict to PASS,
#     which is a RECOVERY — SILENT by design (no Chat alert); confirm revert on the
#     dashboard tile, not in Chat.
#   * cp9_backups <-> cp6_colocate share aegis-sql-demo. cp6_colocate's
#     --backup-location patch requires backups ENABLED — never run it while
#     cp9_backups is applied. Revert one before applying the other.
#   * lov_unknown targets aegis-app-nobackup-8472 (Project C) — its Cloud SQL
#     aegis-app-sql-c is CP-9 FAIL (no backups), so blinding the collector gives a
#     genuine "attacker hides a real failure" story. The collector reads fleet
#     projects via a FOLDER-level grant, so a project-level role REVOKE is a no-op;
#     this beat uses a project-scoped IAM DENY policy instead (the only thing that
#     overrides an inherited allow). IAM deny can take a few minutes to propagate —
#     REHEARSE it, and prefer applying it early / leaving it applied and showing the
#     steady UNKNOWN on camera rather than waiting on live propagation.
#   * new_resource (Cloud SQL create/delete) takes MINUTES — start it early.
#     new_resource_disk is the fast on-camera auto-enroll beat.
#
# Usage: bash scripts/demo_mutate.sh <control> apply|revert
#   controls: cp9_backups au2_exempt au3_logtype au6_exclusion au94_iam
#             au11_retention cp6_colocate lov_unknown si4_metric
#             cp9_disk new_resource new_resource_disk
set -euo pipefail

PROJECT="${AEGIS_PROJECT:-aegis-8472}"          # host project
REGION="${AEGIS_REGION:-europe-west1}"
ORG_ID="${AEGIS_ORG_ID:?set AEGIS_ORG_ID to your GCP org id (see .env.example)}"

# Fleet Cloud SQL instance the demo mutates (defaults to the host demo instance).
FLEET_SQL="${AEGIS_FLEET_SQL:-aegis-sql-demo}"
FLEET_SQL_PROJECT="${AEGIS_FLEET_SQL_PROJECT:-${PROJECT}}"

ORG_SINK="${AEGIS_ORG_SINK:-aegis-org-sink}"
CENTRAL_BUCKET="${AEGIS_CENTRAL_LOG_BUCKET:-aegis-central-logs-${PROJECT}}"

# NAMED, non-privileged test principals/resources (NEVER allUsers).
TEST_SA="${AEGIS_DEMO_TEST_SA:-aegis-demo-tester@${PROJECT}.iam.gserviceaccount.com}"
# Project whose auditConfigs the au2_exempt demo edits (a fleet APP project by default,
# so the host's own AU-2 PASS evidence is never disturbed).
AU2_PROJECT="${AEGIS_DEMO_AU2_PROJECT:-${AEGIS_PROJECT_C:-aegis-app-nobackup-8472}}"
# Project whose collector read is denied for the loss-of-visibility (UNKNOWN) beat.
# Defaults to Project C (nobackup) whose Cloud SQL is CP-9 FAIL, so blinding the
# collector demonstrates the headline "attacker turns a real FAIL into UNKNOWN".
LOV_PROJECT="${AEGIS_DEMO_LOV_PROJECT:-${AEGIS_PROJECT_C:-aegis-app-nobackup-8472}}"
COLLECTOR_EMAIL="${AEGIS_COLLECTOR_EMAIL:-aegis-collector@${PROJECT}.iam.gserviceaccount.com}"

# Project whose allServices audit log types the au3_logtype beat edits. Defaults to the
# host (regulated + DATA_READ/DATA_WRITE on), so the same edit flips BOTH AU-3 (audit
# content) and data_access (eligible store with Data Access logging off).
AU3_PROJECT="${AEGIS_DEMO_AU3_PROJECT:-${PROJECT}}"

# Detective log-based metric the si4_metric beat deletes/recreates (SI-4). Definition
# mirrors scripts/bootstrap_targets.sh so revert restores the exact metric.
SI4_METRIC="${AEGIS_DEMO_SI4_METRIC:-aegis_sink_deletions}"
SI4_METRIC_DESC="Logging sink deletions (export-pipeline tampering)"
SI4_METRIC_FILTER='protoPayload.methodName="google.logging.v2.ConfigServiceV2.DeleteSink"'

# Throwaway retention bucket for au11_retention (NEVER the real/locked buckets).
DEMO_LOCK_SUFFIX="${AEGIS_DEMO_LOCK_SUFFIX:-demo}"
DEMO_LOCK_BUCKET="${AEGIS_DEMO_LOCK_BUCKET:-aegis-demo-lock-${DEMO_LOCK_SUFFIX}}"

# Compute-disk live beat (cp9_disk): detach/attach the snapshot schedule on the host disk.
ZONE="${AEGIS_ZONE:-europe-west1-b}"
DEMO_DISK="${AEGIS_DEMO_DISK:-aegis-disk-demo}"
SNAP_POLICY="${AEGIS_SNAP_POLICY:-aegis-snap-sched}"

# Auto-enrollment beats (new_resource / new_resource_disk): create a NON-compliant
# resource in a fleet APP project so the CAI feed auto-enrolls + alerts; revert DELETES it.
NEW_RES_PROJECT="${AEGIS_DEMO_NEW_PROJECT:-${AEGIS_PROJECT_C:-aegis-app-nobackup-8472}}"
NEW_SQL="${AEGIS_DEMO_NEW_SQL:-aegis-demo-newsql}"
NEW_DISK="${AEGIS_DEMO_NEW_DISK:-aegis-demo-newdisk}"
SQL_DBVER="${AEGIS_DEMO_SQL_DBVER:-POSTGRES_15}"
SQL_TIER="${AEGIS_DEMO_SQL_TIER:-db-f1-micro}"

TMPDIR_POLICY="${TMPDIR:-/tmp}"

usage() {
  cat >&2 <<USAGE
Usage: bash scripts/demo_mutate.sh <control> apply|revert

Controls (each flips exactly one verdict; apply + revert):
  cp9_backups     CP-9 PASS->FAIL : disable Cloud SQL automated backups on ${FLEET_SQL}
  au2_exempt      AU-2 PASS->FAIL : add an exemptedMember (a test SA) to ${AU2_PROJECT} auditConfigs
  au3_logtype     AU-3+data_access PASS->FAIL : remove DATA_READ/DATA_WRITE log types on ${AU3_PROJECT}
  au6_exclusion   AU-6 PASS->FAIL : add an exclusion filter to org sink ${ORG_SINK}
  au94_iam        AU-9(4) PASS->FAIL : add a non-priv test SA to gs://${CENTRAL_BUCKET} IAM
  au11_retention  AU-11 PASS->FAIL : lower retention <365d on THROWAWAY gs://${DEMO_LOCK_BUCKET}
  cp6_colocate    CP-6 PASS->FAIL : co-locate ${FLEET_SQL} backups in-region (europe-west1)
  lov_unknown     FAIL->UNKNOWN  : IAM-DENY collector SA Cloud SQL read on ${LOV_PROJECT}
                                   (the "attacker turns FAIL into UNKNOWN" beat;
                                    IAM deny may take minutes to propagate)
  si4_metric      SI-4 PASS->FAIL : delete detective metric ${SI4_METRIC} on ${PROJECT}
                                   (revert recreates it from the bootstrap definition)
  cp9_disk        CP-9 PASS->FINDING : detach snapshot policy ${SNAP_POLICY} from disk ${DEMO_DISK}
                                   (Compute parity — the alert pipeline covers disks too)
  new_resource    auto-enroll FAIL : create --no-backup Cloud SQL ${NEW_SQL} in ${NEW_RES_PROJECT}
                                   (CAI feed auto-enrolls it; revert DELETES it; ~minutes)
  new_resource_disk auto-enroll FINDING : create unscheduled disk ${NEW_DISK} in ${NEW_RES_PROJECT}
                                   (fast on-camera auto-enroll beat; revert DELETES it)
USAGE
  exit 2
}

[[ $# -eq 2 ]] || usage
CONTROL="$1"
ACTION="$2"
case "$ACTION" in
  apply|revert) ;;
  *) echo "ERROR: action must be 'apply' or 'revert' (got '${ACTION}')." >&2; usage ;;
esac

# ---------------------------------------------------------------------------
# cp9_backups — Cloud SQL automated backups OFF (CP-9 PASS -> FAIL).
# ---------------------------------------------------------------------------
do_cp9_backups() {
  # TWO sequential patches each — gcloud refuses --[no-]enable-point-in-time-recovery in
  # the SAME patch as --no-backup, and refuses --no-backup while PITR is on; and there is
  # NO --backup flag (re-enable backups via --backup-start-time). So:
  #   apply : disable PITR first, THEN --no-backup.
  #   revert: re-enable backups (--backup-start-time) first, THEN re-enable PITR.
  if [[ "$ACTION" == "apply" ]]; then
    echo "[cp9_backups] apply: disabling PITR, then automated backups on ${FLEET_SQL}..."
    gcloud sql instances patch "$FLEET_SQL" --project "$FLEET_SQL_PROJECT" \
      --no-enable-point-in-time-recovery --quiet
    gcloud sql instances patch "$FLEET_SQL" --project "$FLEET_SQL_PROJECT" \
      --no-backup --quiet
  else
    echo "[cp9_backups] revert: re-enabling automated backups, then PITR on ${FLEET_SQL}..."
    # --backup-start-time re-enables daily automated backups (location persists); PITR was
    # ON pre-demo, so re-enable it once backups are back on.
    gcloud sql instances patch "$FLEET_SQL" --project "$FLEET_SQL_PROJECT" \
      --backup-start-time=03:00 --quiet
    gcloud sql instances patch "$FLEET_SQL" --project "$FLEET_SQL_PROJECT" \
      --enable-point-in-time-recovery --quiet
  fi
}

# ---------------------------------------------------------------------------
# au2_exempt — add/remove an exemptedMember on a project's auditConfigs
# (AU-2 PASS -> FAIL). Named test SA only, NEVER allUsers.
# ---------------------------------------------------------------------------
do_au2_exempt() {
  local raw new
  raw="${TMPDIR_POLICY}/aegis-demo-${AU2_PROJECT}-au2.json"
  new="${TMPDIR_POLICY}/aegis-demo-${AU2_PROJECT}-au2.new.json"
  command -v jq >/dev/null 2>&1 || { echo "ERROR: jq required for au2_exempt." >&2; exit 1; }
  gcloud projects get-iam-policy "$AU2_PROJECT" --format=json > "$raw"
  if [[ "$ACTION" == "apply" ]]; then
    echo "[au2_exempt] apply: adding exemptedMember ${TEST_SA} to ${AU2_PROJECT} auditConfigs..."
    # Add the test SA as an exemptedMember on every allServices auditLogConfig.
    jq --arg m "serviceAccount:${TEST_SA}" '
      .auditConfigs = ((.auditConfigs // []) | map(
        if .service == "allServices" then
          .auditLogConfigs = (.auditLogConfigs | map(
            .exemptedMembers = (((.exemptedMembers // []) + [$m]) | unique)))
        else . end))
    ' "$raw" > "$new"
  else
    echo "[au2_exempt] revert: removing exemptedMember ${TEST_SA} from ${AU2_PROJECT} auditConfigs..."
    jq --arg m "serviceAccount:${TEST_SA}" '
      .auditConfigs = ((.auditConfigs // []) | map(
        if .service == "allServices" then
          .auditLogConfigs = (.auditLogConfigs | map(
            .exemptedMembers = ((.exemptedMembers // []) | map(select(. != $m)))
            | if (.exemptedMembers | length) == 0 then del(.exemptedMembers) else . end))
        else . end))
    ' "$raw" > "$new"
  fi
  gcloud projects set-iam-policy "$AU2_PROJECT" "$new" >/dev/null
}

# ---------------------------------------------------------------------------
# au3_logtype — remove/restore the DATA_READ + DATA_WRITE allServices audit log types
# on a regulated project (default the host). AU-3 audit-content coverage requires the
# required event-class log types ENABLED; dropping the Data Access types flips AU-3
# PASS -> FAIL. Because the host is a regulated data store, the SAME edit also flips
# data_access (eligible store with Data Access logging off) PASS -> FAIL — one beat,
# two honest transitions. ADMIN_READ is left in place (AU-2 stays PASS). Reversible.
# ---------------------------------------------------------------------------
do_au3_logtype() {
  local raw new
  raw="${TMPDIR_POLICY}/aegis-demo-${AU3_PROJECT}-au3.json"
  new="${TMPDIR_POLICY}/aegis-demo-${AU3_PROJECT}-au3.new.json"
  command -v jq >/dev/null 2>&1 || { echo "ERROR: jq required for au3_logtype." >&2; exit 1; }
  gcloud projects get-iam-policy "$AU3_PROJECT" --format=json > "$raw"
  if [[ "$ACTION" == "apply" ]]; then
    echo "[au3_logtype] apply: removing DATA_READ/DATA_WRITE log types from ${AU3_PROJECT} allServices -> AU-3 + data_access FAIL..."
    jq '
      .auditConfigs = ((.auditConfigs // []) | map(
        if .service == "allServices" then
          .auditLogConfigs = ((.auditLogConfigs // [])
            | map(select(.logType != "DATA_READ" and .logType != "DATA_WRITE")))
        else . end))
    ' "$raw" > "$new"
  else
    echo "[au3_logtype] revert: restoring DATA_READ/DATA_WRITE log types on ${AU3_PROJECT} allServices..."
    jq '
      .auditConfigs = ((.auditConfigs // []) | map(
        if .service == "allServices" then
          .auditLogConfigs = (((.auditLogConfigs // [])
            + [{"logType":"DATA_READ"},{"logType":"DATA_WRITE"}]) | unique_by(.logType))
        else . end))
    ' "$raw" > "$new"
  fi
  gcloud projects set-iam-policy "$AU3_PROJECT" "$new" >/dev/null
}

# ---------------------------------------------------------------------------
# au6_exclusion — add/remove an exclusion filter on the org sink (AU-6 PASS -> FAIL).
# Operates on the REAL org sink (the exclusion path is reversible — NOT a delete).
# ---------------------------------------------------------------------------
do_au6_exclusion() {
  if [[ "$ACTION" == "apply" ]]; then
    echo "[au6_exclusion] apply: adding exclusion 'demo-excl' to org sink ${ORG_SINK}..."
    # validate: `gcloud logging sinks update --add-exclusion=name=...,filter=...`
    gcloud logging sinks update "$ORG_SINK" --organization="$ORG_ID" \
      --add-exclusion='name=demo-excl,filter=resource.type=gce_instance' --quiet
  else
    echo "[au6_exclusion] revert: removing exclusion 'demo-excl' from org sink ${ORG_SINK}..."
    # validate: `gcloud logging sinks update --remove-exclusion=<name>`
    gcloud logging sinks update "$ORG_SINK" --organization="$ORG_ID" \
      --remove-exclusion=demo-excl --quiet
  fi
}

# ---------------------------------------------------------------------------
# au94_iam — add/remove a NON-privileged named test SA on the central log bucket
# IAM (AU-9(4) PASS -> FAIL: read access ⊄ defined privileged set). NEVER allUsers.
# ---------------------------------------------------------------------------
do_au94_iam() {
  if [[ "$ACTION" == "apply" ]]; then
    echo "[au94_iam] apply: granting ${TEST_SA} objectViewer on gs://${CENTRAL_BUCKET}..."
    gcloud storage buckets add-iam-policy-binding "gs://${CENTRAL_BUCKET}" \
      --member="serviceAccount:${TEST_SA}" --role="roles/storage.objectViewer" \
      --project "$PROJECT" >/dev/null
  else
    echo "[au94_iam] revert: removing ${TEST_SA} objectViewer from gs://${CENTRAL_BUCKET}..."
    gcloud storage buckets remove-iam-policy-binding "gs://${CENTRAL_BUCKET}" \
      --member="serviceAccount:${TEST_SA}" --role="roles/storage.objectViewer" \
      --project "$PROJECT" >/dev/null
  fi
}

# ---------------------------------------------------------------------------
# au11_retention — lower retention <365d on a THROWAWAY bucket (AU-11 PASS -> FAIL).
# NEVER the real/locked central or evidence buckets. Creates the throwaway if absent.
# ---------------------------------------------------------------------------
do_au11_retention() {
  # Hard guard: refuse to operate on the real/sensitive buckets even if misconfigured.
  case "$DEMO_LOCK_BUCKET" in
    "$CENTRAL_BUCKET"|aegis-evidence-*|aegis-central-logs-*)
      echo "ERROR: refusing to mutate retention on a real/protected bucket '${DEMO_LOCK_BUCKET}'." >&2
      echo "       au11_retention only operates on a throwaway gs://aegis-demo-lock-<suffix>." >&2
      exit 1 ;;
  esac
  # Create the throwaway bucket if absent (UNLOCKED, short retention — disposable).
  if ! gcloud storage buckets describe "gs://${DEMO_LOCK_BUCKET}" --project "$PROJECT" >/dev/null 2>&1; then
    echo "[au11_retention] creating throwaway gs://${DEMO_LOCK_BUCKET} (UNLOCKED)..."
    gcloud storage buckets create "gs://${DEMO_LOCK_BUCKET}" \
      --project "$PROJECT" --location "$REGION" \
      --uniform-bucket-level-access --public-access-prevention
  fi
  if [[ "$ACTION" == "apply" ]]; then
    echo "[au11_retention] apply: setting retention 30d (<365d) on gs://${DEMO_LOCK_BUCKET} -> AU-11 FAIL..."
    # validate: `gcloud storage buckets update --retention-period=30d` (UNLOCKED bucket).
    gcloud storage buckets update "gs://${DEMO_LOCK_BUCKET}" \
      --retention-period=30d --project "$PROJECT"
  else
    echo "[au11_retention] revert: raising retention back to 365d on gs://${DEMO_LOCK_BUCKET}..."
    # Bucket is UNLOCKED, so retention can be raised back (or just let the throwaway age out).
    gcloud storage buckets update "gs://${DEMO_LOCK_BUCKET}" \
      --retention-period=365d --project "$PROJECT"
  fi
}

# ---------------------------------------------------------------------------
# cp6_colocate — point Cloud SQL backups to the SAME region as primary (CP-6 PASS ->
# FAIL: co-located, not offsite). Revert restores the EU multi-region (offsite).
# ---------------------------------------------------------------------------
do_cp6_colocate() {
  if [[ "$ACTION" == "apply" ]]; then
    echo "[cp6_colocate] apply: co-locating ${FLEET_SQL} backups in-region (${REGION}) -> CP-6 FAIL..."
    # validate: --backup-location accepts a region; in-region == co-located == FAIL.
    gcloud sql instances patch "$FLEET_SQL" --project "$FLEET_SQL_PROJECT" \
      --backup-location="$REGION" --quiet
  else
    echo "[cp6_colocate] revert: restoring offsite EU multi-region backup location for ${FLEET_SQL}..."
    # validate: 'eu' multi-region is offsite from europe-west1 -> CP-6 PASS.
    gcloud sql instances patch "$FLEET_SQL" --project "$FLEET_SQL_PROJECT" \
      --backup-location=eu --quiet
  fi
}

# ---------------------------------------------------------------------------
# lov_unknown — deny the collector SA's Cloud SQL read on ONE project, so the
# collector can no longer observe that project's databases and records UNKNOWN
# (never a synthesized PASS). The headline "attacker turns FAIL into UNKNOWN" beat.
#
# WHY A DENY POLICY (not a role revoke): the collector gets roles/cloudsql.viewer
# at the BOUNDARY FOLDER level (bootstrap_fleet.sh), so a project-level
# remove-iam-policy-binding does NOT remove the inherited grant — it is a no-op and
# the collector keeps reading. An IAM DENY policy attached to the project overrides
# the inherited allow and is the only reliable way to blind ONE project.
#
# NOTE: IAM deny changes can take a few minutes (worst case longer) to propagate.
# Rehearse this beat; prefer applying it early and showing the steady UNKNOWN.
# ---------------------------------------------------------------------------
LOV_DENY_POLICY_ID="${AEGIS_DEMO_LOV_POLICY_ID:-aegis-lov-deny}"
do_lov_unknown() {
  local attach="cloudresourcemanager.googleapis.com/projects/${LOV_PROJECT}"
  local pfile="${TMPDIR_POLICY}/aegis-lov-deny.yaml"
  if [[ "$ACTION" == "apply" ]]; then
    echo "[lov_unknown] apply: IAM-deny ${COLLECTOR_EMAIL} Cloud SQL read on ${LOV_PROJECT} -> UNKNOWN..."
    cat > "$pfile" <<YAML
rules:
- denyRule:
    deniedPrincipals:
    - principal://iam.googleapis.com/projects/-/serviceAccounts/${COLLECTOR_EMAIL}
    deniedPermissions:
    - cloudsql.googleapis.com/instances.list
    - cloudsql.googleapis.com/instances.get
    - cloudsql.googleapis.com/backupRuns.list
YAML
    # Delete-then-create keeps apply idempotent and surfaces real create errors.
    gcloud iam policies delete "$LOV_DENY_POLICY_ID" \
      --attachment-point="$attach" --kind=denypolicies >/dev/null 2>&1 || true
    gcloud iam policies create "$LOV_DENY_POLICY_ID" \
      --attachment-point="$attach" --kind=denypolicies --policy-file="$pfile"
    echo "[lov_unknown] deny policy '${LOV_DENY_POLICY_ID}' applied on ${LOV_PROJECT}."
    echo "             (IAM deny may take a few minutes to take effect; then force a run.)"
  else
    echo "[lov_unknown] revert: removing deny policy '${LOV_DENY_POLICY_ID}' on ${LOV_PROJECT}..."
    gcloud iam policies delete "$LOV_DENY_POLICY_ID" \
      --attachment-point="$attach" --kind=denypolicies >/dev/null 2>&1 || true
    echo "[lov_unknown] deny removed; collector read restored (propagation may take a few minutes)."
  fi
}

# ---------------------------------------------------------------------------
# si4_metric — delete/recreate a high-risk-change detective log-based metric (SI-4
# PASS -> FAIL: a required detection rule goes missing). revert recreates the metric
# with the SAME description + filter as scripts/bootstrap_targets.sh, so the detective
# layer is restored exactly. Touches only this named metric, not the alert policies.
# ---------------------------------------------------------------------------
do_si4_metric() {
  if [[ "$ACTION" == "apply" ]]; then
    echo "[si4_metric] apply: deleting detective metric ${SI4_METRIC} on ${PROJECT} -> SI-4 FAIL..."
    # validate: `gcloud logging metrics delete <name>` removes a log-based metric.
    gcloud logging metrics delete "$SI4_METRIC" --project "$PROJECT" --quiet || \
      echo "  (already absent)"
  else
    echo "[si4_metric] revert: recreating detective metric ${SI4_METRIC} on ${PROJECT}..."
    # validate: --description/--log-filter spelling per `gcloud logging metrics create --help`.
    gcloud logging metrics create "$SI4_METRIC" --project "$PROJECT" \
      --description="$SI4_METRIC_DESC" --log-filter="$SI4_METRIC_FILTER" >/dev/null 2>&1 || \
    gcloud logging metrics update "$SI4_METRIC" --project "$PROJECT" \
      --description="$SI4_METRIC_DESC" --log-filter="$SI4_METRIC_FILTER" >/dev/null
  fi
}

# ---------------------------------------------------------------------------
# cp9_disk — detach/attach the snapshot-schedule policy on the host Compute disk
# (CP-9 enrollment PASS -> FINDING). Proves the alert pipeline covers COMPUTE, not
# just Cloud SQL. Reversible: revert re-attaches the same named policy.
# ---------------------------------------------------------------------------
do_cp9_disk() {
  if [[ "$ACTION" == "apply" ]]; then
    echo "[cp9_disk] apply: detaching snapshot policy ${SNAP_POLICY} from ${DEMO_DISK} -> CP-9 FINDING..."
    # validate: `gcloud compute disks remove-resource-policies <d> --resource-policies=<p>`
    gcloud compute disks remove-resource-policies "$DEMO_DISK" \
      --zone="$ZONE" --project "$PROJECT" --resource-policies="$SNAP_POLICY" --quiet
  else
    echo "[cp9_disk] revert: re-attaching snapshot policy ${SNAP_POLICY} to ${DEMO_DISK}..."
    # validate: `gcloud compute disks add-resource-policies <d> --resource-policies=<p>`
    gcloud compute disks add-resource-policies "$DEMO_DISK" \
      --zone="$ZONE" --project "$PROJECT" --resource-policies="$SNAP_POLICY" --quiet
  fi
}

# ---------------------------------------------------------------------------
# new_resource — CREATE a non-compliant Cloud SQL instance in a fleet app project
# (no record yet -> CAI feed auto-enrolls -> scoped run records CP-9 FAIL + alert).
# revert DELETES it. Proves "a new resource is automatically picked up and evidenced."
# NOTE: SQL create/delete takes a few MINUTES — start it early; the disk beat below is
# the fast on-camera one.
# ---------------------------------------------------------------------------
do_new_resource() {
  if [[ "$ACTION" == "apply" ]]; then
    if gcloud sql instances describe "$NEW_SQL" --project "$NEW_RES_PROJECT" >/dev/null 2>&1; then
      echo "[new_resource] ${NEW_SQL} already exists in ${NEW_RES_PROJECT} — skipping create."
      return
    fi
    echo "[new_resource] apply: creating --no-backup Cloud SQL ${NEW_SQL} in ${NEW_RES_PROJECT} (auto-enroll -> CP-9 FAIL)..."
    gcloud sql instances create "$NEW_SQL" \
      --project "$NEW_RES_PROJECT" \
      --database-version="$SQL_DBVER" --tier="$SQL_TIER" --region="$REGION" \
      --availability-type=zonal --storage-size=10GB --storage-type=SSD \
      --no-backup --root-password="$(openssl rand -base64 24)" --quiet
  else
    echo "[new_resource] revert: deleting Cloud SQL ${NEW_SQL} from ${NEW_RES_PROJECT}..."
    gcloud sql instances delete "$NEW_SQL" --project "$NEW_RES_PROJECT" --quiet || \
      echo "  (already absent)"
  fi
}

# ---------------------------------------------------------------------------
# new_resource_disk — CREATE a Compute disk with NO snapshot schedule in a fleet app
# project (auto-enroll -> CP-9 enrollment FINDING + alert). revert DELETES it. The FAST
# on-camera auto-enrollment beat (disk create/delete is seconds, not minutes).
# ---------------------------------------------------------------------------
do_new_resource_disk() {
  if [[ "$ACTION" == "apply" ]]; then
    if gcloud compute disks describe "$NEW_DISK" --zone="$ZONE" --project "$NEW_RES_PROJECT" >/dev/null 2>&1; then
      echo "[new_resource_disk] ${NEW_DISK} already exists in ${NEW_RES_PROJECT} — skipping create."
      return
    fi
    echo "[new_resource_disk] apply: creating unscheduled Compute disk ${NEW_DISK} in ${NEW_RES_PROJECT} (auto-enroll -> CP-9 FINDING)..."
    gcloud compute disks create "$NEW_DISK" \
      --project "$NEW_RES_PROJECT" --zone="$ZONE" --size=10GB --type=pd-standard
  else
    echo "[new_resource_disk] revert: deleting Compute disk ${NEW_DISK} from ${NEW_RES_PROJECT}..."
    gcloud compute disks delete "$NEW_DISK" --zone="$ZONE" --project "$NEW_RES_PROJECT" --quiet || \
      echo "  (already absent)"
  fi
}

case "$CONTROL" in
  cp9_backups)       do_cp9_backups ;;
  au2_exempt)        do_au2_exempt ;;
  au3_logtype)       do_au3_logtype ;;
  au6_exclusion)     do_au6_exclusion ;;
  au94_iam)          do_au94_iam ;;
  au11_retention)    do_au11_retention ;;
  cp6_colocate)      do_cp6_colocate ;;
  lov_unknown)       do_lov_unknown ;;
  si4_metric)        do_si4_metric ;;
  cp9_disk)          do_cp9_disk ;;
  new_resource)      do_new_resource ;;
  new_resource_disk) do_new_resource_disk ;;
  *) echo "ERROR: unknown control '${CONTROL}'." >&2; usage ;;
esac

echo "[demo_mutate] ${CONTROL} ${ACTION} done. Trigger/await a run; watch Google Chat for the transition."
