#!/usr/bin/env python3
"""PreToolUse guard (PRD §10) — build-time determinism + Separation of Duties.

Blocks (exit 2 → tool call denied, stderr returned to the model):
  1. Ad-hoc MUTATING cloud commands (gcloud/gsutil/bq/kms IAM, create/delete/...).
     Infra changes must go through the reviewed `scripts/bootstrap_gcp.sh`
     (which is allowlisted) — so the agent can never weaken the evidence store.
  2. Any read/copy/print of SECRET material (SA key JSON, .env, ADC) — keeps
     secrets out of the model's context (the "no-secrets-to-AI" architectural story).

Read-only verbs (describe/list/get/...) pass straight through. Reads this exact
contract from stdin per code.claude.com/docs/en/hooks.
"""

import json
import re
import sys

# Scripts that are permitted to mutate cloud state (reviewed, idempotent).
ALLOWLISTED_SCRIPTS = (
    "scripts/verify_gcp.sh",
    "scripts/bootstrap_gcp.sh",
    "scripts/bootstrap_cicd.sh",
    "scripts/bootstrap_org.sh",
    "scripts/bootstrap_targets.sh",
    "scripts/bootstrap_backup_targets.sh",
    "scripts/restore_harness.sh",
    "scripts/bootstrap_run_iam.sh",
    "scripts/bootstrap_scheduler.sh",
    "scripts/lock_evidence_bucket.sh",
    "scripts/bootstrap_trigger.sh",
    "scripts/bootstrap_fleet.sh",
    "scripts/demo_mutate.sh",
)

# Mutating subcommands across gcloud/gsutil/bq.
MUTATING = re.compile(
    r"\b(create|delete|update|patch|set|unset|add-iam-policy-binding|"
    r"remove-iam-policy-binding|set-iam-policy|enable|disable|deploy|"
    r"add|remove|lock|rm|mb|rb|cp|mv|import|insert|load)\b"
)
CLOUD_CLI = re.compile(r"\b(gcloud|gsutil|bq|terraform)\b")

# Secret material — never let it reach the model.
SECRET_PATHS = re.compile(
    r"(-key\.json|_key\.json|service-account.*\.json|"
    r"application_default_credentials\.json|(^|/)\.env(\.|$))"
)
READ_CMDS = re.compile(r"\b(cat|less|more|head|tail|bat|cp|scp|strings|xxd|od|nl)\b")


def block(reason: str) -> None:
    print(f"[aegis pre-tool-use] BLOCKED: {reason}", file=sys.stderr)
    sys.exit(2)


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except Exception:
        sys.exit(0)  # never break the session on a malformed payload

    tool = data.get("tool_name", "")
    ti = data.get("tool_input", {}) or {}

    # File tools: block touching secret material.
    if tool in ("Read", "Edit", "Write", "NotebookEdit"):
        path = ti.get("file_path", "") or ti.get("notebook_path", "")
        if path and SECRET_PATHS.search(path):
            block(f"access to secret file '{path}' is not allowed (PRD §9)")
        sys.exit(0)

    if tool != "Bash":
        sys.exit(0)

    cmd = ti.get("command", "") or ""

    # Allow the reviewed provisioning/verify scripts to run as-is.
    if any(s in cmd for s in ALLOWLISTED_SCRIPTS):
        sys.exit(0)

    # Block secret reads via shell.
    if READ_CMDS.search(cmd) and SECRET_PATHS.search(cmd):
        block("reading secret material via shell is not allowed (PRD §9)")

    # Allow cleanup of throwaway restore instances (disposable by design — the restore
    # harness creates `aegis-restore-<ts>` temp instances and must be able to delete them,
    # incl. when a slow op left one orphaned). Narrow, named-pattern exception.
    if re.search(r"gcloud sql instances delete\s+aegis-restore-\d+", cmd):
        sys.exit(0)

    # Block ad-hoc cloud mutations.
    if CLOUD_CLI.search(cmd) and MUTATING.search(cmd):
        block(
            "ad-hoc cloud mutation denied — route infra changes through "
            "scripts/bootstrap_gcp.sh (build-time SoD, PRD §10)"
        )

    sys.exit(0)


if __name__ == "__main__":
    main()
