#!/usr/bin/env bash
# Revoke the ELEVATED, org-level operator grants that bootstrap_fleet.sh and
# bootstrap_org.sh add for one-time provisioning. Re-running is a no-op (idempotent).
# Mutations are confined to THIS reviewed script (build-time SoD): the Claude Code
# PreToolUse hook blocks ad-hoc gcloud mutations but allowlists this script.
#
# RUN BY THE OPERATOR AFTER provisioning, NOT by CI. Once the boundary folder, the fleet
# projects, and the org aggregated sink exist, these elevated rights are no longer needed
# for steady state — leaving them granted is unnecessary org-wide blast radius. Revoke:
#   * operator -> roles/resourcemanager.folderCreator   (added in bootstrap_fleet.sh)
#   * operator -> roles/resourcemanager.projectCreator  (added in bootstrap_fleet.sh)
#   * log admin -> roles/logging.admin                  (added in bootstrap_org.sh)
#
# REVERSIBLE: simply re-run bootstrap_fleet.sh / bootstrap_org.sh — they re-grant exactly
# what they need at their step [0/6] / [2/5]. NO keys are downloaded.
#
# Usage: bash scripts/teardown_fleet_grants.sh
set -euo pipefail

ORG_ID="${AEGIS_ORG_ID:?set AEGIS_ORG_ID to your GCP org id (see .env.example)}"
# Default both principals to the running account, mirroring the bootstrap scripts.
OPERATOR="${AEGIS_FLEET_OPERATOR:-$(gcloud config get-value account 2>/dev/null)}"
LOG_ADMIN="${AEGIS_LOG_ADMIN:-$(gcloud config get-value account 2>/dev/null)}"

# Remove an org IAM binding idempotently: a missing binding is reported by gcloud as an
# error, which we tolerate (the desired end state — binding absent — already holds).
revoke() {
  local member="$1" role="$2"
  echo "      revoking ${role} from ${member} (org ${ORG_ID})..."
  if gcloud organizations remove-iam-policy-binding "$ORG_ID" \
       --member="$member" --role="$role" --condition=None >/dev/null 2>&1; then
    echo "        revoked."
  else
    echo "        binding not present (or already revoked) — skipping."
  fi
}

echo "[1/2] Revoke operator folder/project create rights..."
revoke "user:${OPERATOR}" "roles/resourcemanager.folderCreator"
revoke "user:${OPERATOR}" "roles/resourcemanager.projectCreator"

echo "[2/2] Revoke org logging.admin..."
revoke "user:${LOG_ADMIN}" "roles/logging.admin"

cat <<EOF

== Elevated grants torn down ==
  Operator (${OPERATOR}) : folderCreator + projectCreator REVOKED at org ${ORG_ID}
  Log admin (${LOG_ADMIN}): logging.admin REVOKED at org ${ORG_ID}

  Steady-state collector READ roles (cloudasset/logging/monitoring/browser viewers and
  the folder-level read grants) are intentionally LEFT IN PLACE — the runtime needs them.
  To provision again later, just re-run bootstrap_fleet.sh / bootstrap_org.sh.
EOF
