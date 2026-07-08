#!/usr/bin/env bash
# Idempotent provisioning of the Aegis multi-project FLEET. Re-running is a no-op.
# Mutations are confined to THIS reviewed script (build-time SoD): the Claude Code
# PreToolUse hook blocks ad-hoc gcloud mutations but allowlists this script.
#
# RUN BY THE OPERATOR (joe), NOT CI: folder + project creation, billing linkage and
# folder-level IAM need org/billing rights the keyless CI deployer SA deliberately
# does NOT have. This is one-time fleet setup, not a CD step.
#
# Provisions a 3-project fleet under a new `aegis-boundary` folder with DELIBERATELY
# DIFFERENT compliance postures, so the SAME control PASSes for some projects and
# FAILs for others (the per-project PASS/FAIL grid the demo shows):
#
#   * A = host aegis-8472         audit ON,  backups ON   -> AU-2 PASS · CP-9 PASS
#   * B = aegis-app-noaudit-8472  audit OFF, backups ON   -> AU-2 FAIL · CP-9 PASS
#   * C = aegis-app-nobackup-8472 audit ON,  backups OFF  -> AU-2 PASS · CP-9 FAIL + enrollment FINDING
#
# Plus a FOLDER-level read grant for the collector SA so it reads every project in
# the boundary, including future ones dropped into the folder (auto-enrollment).
#
# The org CAI feed + `aegis-org-sink` already include children, so B/C route logs
# and emit asset-change events with NO extra wiring.
#
# NO service-account keys are downloaded. Cloud SQL root passwords are generated at
# runtime, never printed, never committed.
#
# Usage: bash scripts/bootstrap_fleet.sh
set -euo pipefail

PROJECT="${AEGIS_PROJECT:-aegis-8472}"          # A = host project
REGION="${AEGIS_REGION:-europe-west1}"
ZONE="${AEGIS_ZONE:-europe-west1-b}"
ORG_ID="${AEGIS_ORG_ID:?set AEGIS_ORG_ID to your GCP org id (see .env.example)}"

FOLDER_NAME="${AEGIS_BOUNDARY_FOLDER_NAME:-aegis-boundary}"
# Globally-unique project ids (override if these defaults are taken).
PROJECT_B="${AEGIS_PROJECT_B:-aegis-app-noaudit-8472}"   # audit OFF / backups ON
PROJECT_C="${AEGIS_PROJECT_C:-aegis-app-nobackup-8472}"  # audit ON  / backups OFF

COLLECTOR_SA="aegis-collector"
COLLECTOR_EMAIL="${AEGIS_COLLECTOR_EMAIL:-${COLLECTOR_SA}@${PROJECT}.iam.gserviceaccount.com}"

DASHBOARD_SA="aegis-dashboard"
DASHBOARD_EMAIL="${AEGIS_DASHBOARD_EMAIL:-${DASHBOARD_SA}@${PROJECT}.iam.gserviceaccount.com}"
# Auditor (human) who navigates the dashboard + opens Logs Explorer links during the demo.
# Opt-in: clear AEGIS_AUDITOR_PRINCIPAL to skip the human grant entirely.
AUDITOR_PRINCIPAL="${AEGIS_AUDITOR_PRINCIPAL-}"

# Cloud SQL flags reused VERBATIM from scripts/bootstrap_backup_targets.sh so the
# fleet's compliant instance matches the host contract exactly.
SQL_TIER="${AEGIS_FLEET_SQL_TIER:-db-f1-micro}"
SQL_DBVER="${AEGIS_FLEET_SQL_DBVER:-POSTGRES_15}"
SQL_B="${AEGIS_FLEET_SQL_B:-aegis-app-sql-b}"            # in B, compliant (backups ON)
SQL_C="${AEGIS_FLEET_SQL_C:-aegis-app-sql-c}"            # in C, NON-compliant (--no-backup)
DISK_C="${AEGIS_FLEET_DISK_C:-aegis-app-disk-c}"         # in C, NO snapshot schedule

if ! command -v jq >/dev/null 2>&1; then
  echo "ERROR: jq is required for the auditConfigs read-modify-write step (project C)." >&2
  echo "       Install jq (e.g. 'brew install jq' / 'apt-get install jq') and re-run." >&2
  exit 1
fi
TMPDIR_POLICY="${TMPDIR:-/tmp}"

# Same API set as bootstrap_gcp.sh / bootstrap_org.sh / bootstrap_run_iam.sh enable
# on the host — every new fleet project gets the read surface the collectors need.
FLEET_APIS=(
  cloudasset.googleapis.com
  run.googleapis.com
  sqladmin.googleapis.com
  compute.googleapis.com
  cloudresourcemanager.googleapis.com
  logging.googleapis.com
  monitoring.googleapis.com
  iam.googleapis.com
  serviceusage.googleapis.com
)

# ---------------------------------------------------------------------------
# Operator create-rights. resourcemanager.organizationAdmin (which the operator holds)
# can MANAGE org IAM but does NOT itself include folders.create / projects.create —
# those live in folderCreator / projectCreator. Self-grant them at the org so this
# script can provision the fleet (idempotent; reversible — remove the bindings to undo).
# The operator already holds billing.admin, so it can link the new projects to billing.
OPERATOR="${AEGIS_FLEET_OPERATOR:-$(gcloud config get-value account 2>/dev/null)}"
echo "[0/6] Ensure operator ${OPERATOR} can create folders/projects (org ${ORG_ID})..."
for ROLE in roles/resourcemanager.folderCreator roles/resourcemanager.projectCreator; do
  gcloud organizations add-iam-policy-binding "$ORG_ID" \
    --member="user:${OPERATOR}" --role="$ROLE" --condition=None >/dev/null
done

# ---------------------------------------------------------------------------
echo "[1/6] Boundary folder '${FOLDER_NAME}' under org ${ORG_ID} (idempotent)..."
# Describe-then-create: look the folder up by display name first; only create if absent.
# validate: `gcloud resource-manager folders list --organization=... --filter=...`
FOLDER_ID="$(gcloud resource-manager folders list \
  --organization="$ORG_ID" \
  --filter="displayName=${FOLDER_NAME}" \
  --format='value(name)' 2>/dev/null | head -n1 | sed 's#^folders/##')"
if [[ -z "$FOLDER_ID" ]]; then
  echo "      creating folder '${FOLDER_NAME}'..."
  # validate: `gcloud resource-manager folders create --display-name --organization`
  gcloud resource-manager folders create \
    --display-name="$FOLDER_NAME" --organization="$ORG_ID" >/dev/null
  FOLDER_ID="$(gcloud resource-manager folders list \
    --organization="$ORG_ID" \
    --filter="displayName=${FOLDER_NAME}" \
    --format='value(name)' 2>/dev/null | head -n1 | sed 's#^folders/##')"
else
  echo "      folder '${FOLDER_NAME}' already exists (folders/${FOLDER_ID}) — skipping create."
fi
if [[ -z "$FOLDER_ID" ]]; then
  echo "ERROR: could not resolve the boundary folder id after create." >&2
  exit 1
fi

# ---------------------------------------------------------------------------
echo "[2/6] Move host ${PROJECT} into folders/${FOLDER_ID} (REVERSIBLE; idempotent)..."
# REVERSIBLE: a project can be moved back out (`gcloud projects move <p> --folder=<old>`
# or `--organization=<org>`); IAM inherits and existing bindings stay. Guard: skip if
# the host is already parented to the folder.
# validate: `gcloud projects describe --format='value(parent.id,parent.type)'`
CUR_PARENT_ID="$(gcloud projects describe "$PROJECT" \
  --format='value(parent.id)' 2>/dev/null || true)"
if [[ "$CUR_PARENT_ID" == "$FOLDER_ID" ]]; then
  echo "      ${PROJECT} already parented to folders/${FOLDER_ID} — skipping move."
else
  echo "      moving ${PROJECT} -> folders/${FOLDER_ID}..."
  # `projects move` is in the beta track (not GA in current gcloud). BEST-EFFORT: moving
  # the host needs resourcemanager.projects.move, which organizationAdmin does NOT include.
  # If denied, the host stays under the org and is included in the fleet via the explicit
  # AEGIS_PROJECTS list (the plan's documented fallback) — so we WARN and continue rather
  # than fail the whole fleet bootstrap. The folder still holds B/C for the folder-level
  # collector read; per-project collection is driven by AEGIS_PROJECTS, not folder parentage.
  if gcloud beta projects move "$PROJECT" --folder="$FOLDER_ID" --quiet 2>/dev/null; then
    echo "      moved ${PROJECT} into the folder."
  else
    echo "  ! WARN: could not move ${PROJECT} (needs resourcemanager.projects.move). Leaving it" >&2
    echo "          under the org; include it in the fleet via AEGIS_PROJECTS=${PROJECT},... ." >&2
  fi
fi

# ---------------------------------------------------------------------------
echo "[3/6] Create projects B + C under the folder; link billing; enable APIs..."
# Derive the SAME billing account the host uses (no hard-coded billing id).
# validate: `gcloud beta billing projects describe <project> --format='value(billingAccountName)'`
BILLING_ACCOUNT="$(gcloud beta billing projects describe "$PROJECT" \
  --format='value(billingAccountName)' 2>/dev/null | sed 's#^billingAccounts/##' || true)"
if [[ -z "$BILLING_ACCOUNT" ]]; then
  echo "  ! WARN: could not derive the host billing account; B/C billing links will be skipped." >&2
  echo "          Set it manually with: gcloud beta billing projects link <p> --billing-account=<id>" >&2
fi

provision_project() {
  local p="$1"
  # Create the project under the folder (idempotent: skip if it already exists).
  if ! gcloud projects describe "$p" >/dev/null 2>&1; then
    echo "      creating project ${p} under folders/${FOLDER_ID}..."
    # validate: `gcloud projects create <id> --folder=<id>`
    gcloud projects create "$p" --folder="$FOLDER_ID" --quiet
  else
    echo "      project ${p} already exists — skipping create."
  fi

  # Link the SAME billing account the host uses (idempotent: skip if already linked).
  if [[ -n "$BILLING_ACCOUNT" ]]; then
    local cur_billing
    # validate: `gcloud beta billing projects describe <p> --format='value(billingAccountName)'`
    cur_billing="$(gcloud beta billing projects describe "$p" \
      --format='value(billingAccountName)' 2>/dev/null | sed 's#^billingAccounts/##' || true)"
    if [[ "$cur_billing" != "$BILLING_ACCOUNT" ]]; then
      echo "      linking ${p} -> billingAccounts/${BILLING_ACCOUNT}..."
      # validate: `gcloud beta billing projects link <p> --billing-account=<id>`
      gcloud beta billing projects link "$p" --billing-account="$BILLING_ACCOUNT" >/dev/null
    else
      echo "      ${p} already linked to the host billing account — skipping link."
    fi
  fi

  # Enable the same API surface the host has (idempotent — `services enable` is a no-op
  # if already enabled). Needs billing linked first.
  echo "      enabling APIs on ${p}..."
  gcloud services enable "${FLEET_APIS[@]}" --project "$p"
}

provision_project "$PROJECT_B"
provision_project "$PROJECT_C"

# ---------------------------------------------------------------------------
echo "[4/6] Mixed posture — B (audit OFF / backups ON), C (audit ON / backups OFF)..."

# --- B: audit OFF -> AU-2 FAIL -------------------------------------------------
# Deliberately do NOT set project auditConfigs on B (no Data Access logging). The
# project keeps whatever inherited default it has, which is the AU-2 FAIL subject.
# (No mutation needed — the ABSENCE of the config is the posture.)
echo "      B (${PROJECT_B}): leaving auditConfigs UNSET -> AU-2/data_access FAIL."

# --- B: backups ON -> CP-9 PASS ------------------------------------------------
# Compliant Cloud SQL instance reusing the EXACT flags from bootstrap_backup_targets.sh.
ROOTPW_B="$(openssl rand -base64 24)"   # runtime-generated; NEVER printed/committed.
if ! gcloud sql instances describe "$SQL_B" --project "$PROJECT_B" >/dev/null 2>&1; then
  echo "      creating compliant Cloud SQL ${SQL_B} in ${PROJECT_B} (backups ON, PITR, retention=7, backup-location=eu)..."
  # validate: flags confirmed current in bootstrap_backup_targets.sh — --backup,
  # --enable-point-in-time-recovery, --retained-backups-count, --retained-transaction-log-days.
  gcloud sql instances create "$SQL_B" \
    --project "$PROJECT_B" \
    --database-version="$SQL_DBVER" \
    --tier="$SQL_TIER" \
    --region="$REGION" \
    --availability-type=zonal \
    --storage-size=10GB \
    --storage-type=SSD \
    --backup \
    --backup-start-time=03:00 \
    --enable-point-in-time-recovery \
    --retained-backups-count=7 \
    --retained-transaction-log-days=7 \
    --backup-location=eu \
    --root-password="$ROOTPW_B"
else
  echo "      Cloud SQL ${SQL_B} already exists in ${PROJECT_B} — skipping create (root password unchanged)."
fi

# --- C: audit ON -> AU-2 PASS --------------------------------------------------
# Full auditConfigs (ADMIN_READ/DATA_READ/DATA_WRITE on allServices, NO exemptions)
# via get-iam-policy -> edit -> set-iam-policy. Mirrors bootstrap_targets.sh exactly.
echo "      C (${PROJECT_C}): setting full allServices auditConfigs (no exemptions) -> AU-2 PASS."
POLICY_RAW="${TMPDIR_POLICY}/aegis-${PROJECT_C}-iam-policy.json"
POLICY_BAK="${TMPDIR_POLICY}/aegis-${PROJECT_C}-iam-policy.bak.json"
POLICY_NEW="${TMPDIR_POLICY}/aegis-${PROJECT_C}-iam-policy.new.json"
gcloud projects get-iam-policy "$PROJECT_C" --format=json > "$POLICY_RAW"
[ -f "$POLICY_BAK" ] || cp "$POLICY_RAW" "$POLICY_BAK"
DESIRED_AC='{"service":"allServices","auditLogConfigs":[{"logType":"ADMIN_READ"},{"logType":"DATA_READ"},{"logType":"DATA_WRITE"}]}'
ALREADY_OK="$(jq --argjson want "$DESIRED_AC" '
  ([.auditConfigs // []][0]
    | map(select(.service == "allServices"))
    | map(select((.auditLogConfigs // [] | map(.logType) | sort)
                 == ($want.auditLogConfigs | map(.logType) | sort)))
    | map(select(any(.auditLogConfigs[]?; (.exemptedMembers // []) | length > 0) | not))
    | length) > 0
' "$POLICY_RAW")"
if [ "$ALREADY_OK" = "true" ]; then
  echo "      ${PROJECT_C} allServices audit config already present (no exemptions) — skipping."
else
  jq --argjson want "$DESIRED_AC" '
    .auditConfigs = (((.auditConfigs // [])
      | map(select(.service != "allServices"))) + [$want])
  ' "$POLICY_RAW" > "$POLICY_NEW"
  gcloud projects set-iam-policy "$PROJECT_C" "$POLICY_NEW" >/dev/null
  echo "      ${PROJECT_C} allServices Data Access logging enabled (backup at ${POLICY_BAK})."
fi

# --- C: backups OFF -> CP-9 FAIL + enrollment FINDING --------------------------
ROOTPW_C="$(openssl rand -base64 24)"   # runtime-generated; NEVER printed/committed.
if ! gcloud sql instances describe "$SQL_C" --project "$PROJECT_C" >/dev/null 2>&1; then
  echo "      creating NON-compliant Cloud SQL ${SQL_C} in ${PROJECT_C} (--no-backup) -> CP-9 FAIL..."
  # validate: --no-backup disables automated backups at create time.
  gcloud sql instances create "$SQL_C" \
    --project "$PROJECT_C" \
    --database-version="$SQL_DBVER" \
    --tier="$SQL_TIER" \
    --region="$REGION" \
    --availability-type=zonal \
    --storage-size=10GB \
    --storage-type=SSD \
    --no-backup \
    --root-password="$ROOTPW_C"
else
  echo "      Cloud SQL ${SQL_C} already exists in ${PROJECT_C} — skipping create (root password unchanged)."
fi

# A Compute disk in C with NO snapshot-schedule resource policy attached -> CP-9
# Compute backup FAIL (unprotected disk), reinforcing C's no-backup posture.
if ! gcloud compute disks describe "$DISK_C" --zone="$ZONE" --project "$PROJECT_C" >/dev/null 2>&1; then
  echo "      creating unprotected Compute disk ${DISK_C} in ${PROJECT_C} (no snapshot schedule) -> CP-9 FAIL..."
  gcloud compute disks create "$DISK_C" \
    --project "$PROJECT_C" \
    --zone="$ZONE" \
    --size=10GB \
    --type=pd-standard
else
  echo "      Compute disk ${DISK_C} already exists in ${PROJECT_C} — skipping create."
fi

# --- Data Access logging scope (Assumption 3): label-driven 3-way demo ---------
# The `data-classification=regulated` label decides which projects are IN SCOPE for
# Data Access logging (a project is eligible iff it holds a regulated data store).
# Engineer Compliant / Caught / Excluded so the label visibly gates scope BOTH ways:
#   A (host): regulated + logging ON  -> data_access PASS  (compliant in-scope)
#   B       : regulated + logging OFF -> data_access FAIL  (CAUGHT: eligible + off)
#   C       : UNLABELLED              -> data_access PASS  (excluded: out of scope)
# (--update-labels is idempotent. The host SQL is created by bootstrap_backup_targets.sh;
#  if it is absent we WARN and continue — re-run this after the host SQL exists.)
HOST_SQL="${AEGIS_SQL_INSTANCE:-aegis-sql-demo}"
echo "      labelling regulated data stores (A=${HOST_SQL}, B=${SQL_B}); leaving C=${SQL_C} UNLABELLED..."
for PR in "${PROJECT}:${HOST_SQL}" "${PROJECT_B}:${SQL_B}"; do
  pr_project="${PR%%:*}"; pr_sql="${PR##*:}"
  if gcloud sql instances describe "$pr_sql" --project "$pr_project" >/dev/null 2>&1; then
    # validate: `--update-labels` on sql instances is BETA-only (not GA) — confirmed
    # at runtime: GA `gcloud sql instances patch --update-labels` errors with
    # "available in one or more alternate release tracks. Try: gcloud beta …".
    gcloud beta sql instances patch "$pr_sql" --project "$pr_project" \
      --update-labels=data-classification=regulated --quiet >/dev/null
    echo "        labelled ${pr_project}/${pr_sql} data-classification=regulated."
  else
    echo "  ! WARN: ${pr_project}/${pr_sql} not found — skipping label (run bootstrap_backup_targets.sh for the host SQL first)." >&2
  fi
done

# ---------------------------------------------------------------------------
echo "[5/6] Collector SA -> FOLDER-level READ (covers every project incl. future ones)..."
# Granting at the FOLDER means new projects dropped into it inherit the read surface
# (auto-enrollment). The org-level cloudasset/logging/monitoring viewers from
# bootstrap_org.sh already cover the fleet; these add the per-project read surface the
# collectors need (Cloud SQL, Compute, project getIamPolicy+auditConfigs, org policy).
for ROLE in \
  roles/cloudsql.viewer \
  roles/compute.viewer \
  roles/iam.securityReviewer \
  roles/orgpolicy.policyViewer; do
  # validate: `gcloud resource-manager folders add-iam-policy-binding <id> --member --role`
  gcloud resource-manager folders add-iam-policy-binding "$FOLDER_ID" \
    --member="serviceAccount:${COLLECTOR_EMAIL}" --role="$ROLE" --condition=None >/dev/null
done
echo "      granted cloudsql.viewer, compute.viewer, iam.securityReviewer, orgpolicy.policyViewer at folders/${FOLDER_ID}."

# Dashboard SA -> FOLDER-level logging.viewer so the per-resource "who & when" audit
# trail populates for EVERY fleet project (host already granted in bootstrap_gcp.sh).
# Least privilege: the dashboard reads Admin Activity logs only (data.audit_events).
gcloud resource-manager folders add-iam-policy-binding "$FOLDER_ID" \
  --member="serviceAccount:${DASHBOARD_EMAIL}" --role="roles/logging.viewer" \
  --condition=None >/dev/null
echo "      granted logging.viewer to dashboard SA at folders/${FOLDER_ID}."

# Auditor (human) -> Admin Activity (logging.viewer) + Data Access (privateLogViewer) so
# the "Audit log (Logs Explorer)" deep-links open without 403. Folder covers B/C; also
# grant on the HOST project explicitly since it may sit outside the boundary folder.
if [[ -n "${AUDITOR_PRINCIPAL}" ]]; then
  for ROLE in roles/logging.viewer roles/logging.privateLogViewer; do
    gcloud resource-manager folders add-iam-policy-binding "$FOLDER_ID" \
      --member="user:${AUDITOR_PRINCIPAL}" --role="$ROLE" --condition=None >/dev/null
    gcloud projects add-iam-policy-binding "$PROJECT" \
      --member="user:${AUDITOR_PRINCIPAL}" --role="$ROLE" --condition=None >/dev/null
  done
  echo "      granted logging.viewer + privateLogViewer to ${AUDITOR_PRINCIPAL} (folder + host)."
fi

# ---------------------------------------------------------------------------
echo "[6/6] done."
cat <<EOF

== Fleet bootstrap complete ==
  Boundary folder : ${FOLDER_NAME}  ->  folders/${FOLDER_ID}
  Project A (host): ${PROJECT}        audit ON  · backups ON   -> AU-2 PASS · CP-9 PASS
  Project B       : ${PROJECT_B}   audit OFF · backups ON   -> AU-2 FAIL · CP-9 PASS
                    Cloud SQL ${SQL_B} (compliant: backups ON, PITR, retention=7, backup-location=eu)
  Project C       : ${PROJECT_C}  audit ON  · backups OFF  -> AU-2 PASS · CP-9 FAIL + enrollment FINDING
                    Cloud SQL ${SQL_C} (--no-backup), Compute disk ${DISK_C} (no snapshot schedule)
  Data Access labels   : A=${HOST_SQL} + B=${SQL_B} -> data-classification=regulated (IN SCOPE);
                         C=${SQL_C} UNLABELLED (out of scope) -> data_access PASS(A) · FAIL(B) · PASS(C)
  Collector folder IAM : cloudsql.viewer, compute.viewer, iam.securityReviewer, orgpolicy.policyViewer
  Dashboard folder IAM : logging.viewer (populates per-resource "who & when" across the fleet)
  Auditor log access   : ${AUDITOR_PRINCIPAL:-<none>} -> logging.viewer + privateLogViewer (folder + host)

  >>> Set these so deployed runs collect the whole fleet:
        AEGIS_BOUNDARY_FOLDER=${FOLDER_ID}
        AEGIS_PROJECTS=${PROJECT},${PROJECT_B},${PROJECT_C}
      (AEGIS_PROJECTS guarantees the host is collected even if it was not moved into the
       folder; wire both into .github/workflows/deploy.yml env: + the collector --set-env-vars)

# ELEVATED GRANTS: this script self-granted the operator org-level folderCreator +
# projectCreator (step [0/6]). Those are no longer needed once the fleet exists — revoke
# them (and the org logging.admin grant from bootstrap_org.sh) when provisioning is done:
#   bash scripts/teardown_fleet_grants.sh
#
# REVERSIBLE: move the host back out with
#   gcloud projects move ${PROJECT} --organization=${ORG_ID}
# (B/C can be shut down / deleted; the folder can be deleted once empty.)

# COST: the 2 EXTRA Cloud SQL instances (${SQL_B}, ${SQL_C}) bill while RUNNABLE.
# Stop them between rehearsals:
#   gcloud sql instances patch ${SQL_B} --project ${PROJECT_B} --activation-policy NEVER
#   gcloud sql instances patch ${SQL_C} --project ${PROJECT_C} --activation-policy NEVER
# Resume with --activation-policy ALWAYS.
EOF
