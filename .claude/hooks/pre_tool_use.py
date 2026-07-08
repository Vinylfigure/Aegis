#!/usr/bin/env python3
"""PreToolUse guard (PRD §10) — build-time DEFENSE-IN-DEPTH, not the security boundary.

This hook is a build-time convenience guard that keeps the *agent* from casually
mutating cloud state or pulling secrets into its context. It is NOT the authoritative
control and must not be mistaken for one. The real enforcement boundaries are:
  (a) the `.claude/settings.json` deny-list (hard-denies mutating gcloud/gsutil/bq
      verbs before they ever reach this hook), and
  (b) real GCP IAM on the runtime service accounts (the collector SA is granted only
      read roles, so it *cannot* mutate regardless of what any command says).
A determined inline script can still craft API calls this regex guard won't catch —
that residual risk is owned by (a) and (b), by design.

Blocks (exit 2 → tool call denied, stderr returned to the model):
  1. Ad-hoc MUTATING cloud commands (gcloud/gsutil/bq create/delete/patch/...), incl.
     inline-interpreter calls into a cloud SDK. Infra changes must go through a reviewed,
     allowlisted `scripts/*.sh` — so the agent can never weaken the evidence store.
  2. Any command that references SECRET material (SA key JSON, .env, ADC) — keeps
     secrets out of the model's context (the "no-secrets-to-AI" architectural story).

The allowlist is anchored to actual script *invocations* (start of command, optional
leading `VAR=val` env-assignments and `bash `/`./` prefix) — merely mentioning a script
name elsewhere in the command does NOT disable the checks. Read-only verbs
(describe/list/get/...) pass straight through. Reads its stdin contract per
code.claude.com/docs/en/hooks.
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
    "scripts/teardown_fleet_grants.sh",
    "scripts/demo_mutate.sh",
)

# Mutating subcommands across gcloud/gsutil/bq.
MUTATING = re.compile(
    r"\b(create|delete|update|patch|set|unset|add-iam-policy-binding|"
    r"remove-iam-policy-binding|set-iam-policy|enable|disable|deploy|"
    r"add|remove|lock|rm|mb|rb|cp|mv|import|insert|load)\b"
)
CLOUD_CLI = re.compile(r"\b(gcloud|gsutil|bq|terraform)\b")

# Inline-interpreter calls into a cloud SDK (e.g. `python -c "from google.cloud ..."`)
# evade the CLI token match above, so catch them too — best-effort defense-in-depth.
INTERPRETER = re.compile(r"\b(python3?|ruby|perl|node|deno)\b")
CLOUD_SDK = re.compile(r"(google\.cloud|googleapiclient|from\s+google|import\s+google|boto3)")

# Secret material — never let it reach the model. Matched anywhere in the command,
# regardless of which command would read it (enumerating readers is a losing game).
# The service-account branch uses [^\s]* (not .*) so it matches real key/creds
# *filenames* without spanning a whole command line — otherwise a read like
# `gcloud iam service-accounts get-iam-policy x --format=json > out.json` would falsely
# match (service-account ... .json) and be blocked.
SECRET_PATHS = re.compile(
    r"(-key\.json|_key\.json|service-account[^\s]*\.json|"
    r"application_default_credentials\.json|(^|/)\.env(\.|$))"
)

# Anchored allowlist matcher: the command (after strip) must START with an allowlisted
# script, tolerating leading `VAR=val` env-assignments and a `bash `/`./` prefix.
# Merely mentioning a script name later in the command does NOT match.
_ALLOWLIST_RE = re.compile(
    r"^(?:\s*\w+=\S+\s+)*(?:bash\s+|\./)?(?:"
    + "|".join(re.escape(s) for s in ALLOWLISTED_SCRIPTS)
    + r")(?:\s|$)"
)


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

    # Allow the reviewed provisioning/verify scripts to run as-is — but ONLY when the
    # command actually *invokes* one (anchored at the start), never when a script name
    # merely appears somewhere in the command text.
    if _ALLOWLIST_RE.match(cmd.strip()):
        sys.exit(0)

    # Block any command that references secret material, regardless of how it is read.
    if SECRET_PATHS.search(cmd):
        block("referencing secret material via shell is not allowed (PRD §9)")

    # Allow cleanup of throwaway restore instances (disposable by design — the restore
    # harness creates `aegis-restore-<ts>` temp instances and must be able to delete them,
    # incl. when a slow op left one orphaned). Narrow, named-pattern exception.
    if re.search(r"gcloud sql instances delete\s+aegis-restore-\d+", cmd):
        sys.exit(0)

    # Block ad-hoc cloud mutations via the CLIs.
    if CLOUD_CLI.search(cmd) and MUTATING.search(cmd):
        block(
            "ad-hoc cloud mutation denied — route infra changes through "
            "a reviewed scripts/*.sh (build-time SoD, PRD §10)"
        )

    # Block inline-interpreter calls into a cloud SDK (best-effort defense-in-depth —
    # the settings deny-list + read-only runtime IAM are the authoritative controls).
    if INTERPRETER.search(cmd) and CLOUD_SDK.search(cmd):
        block(
            "inline cloud-SDK call denied — route infra changes through "
            "a reviewed scripts/*.sh (build-time SoD, PRD §10)"
        )

    sys.exit(0)


if __name__ == "__main__":
    main()
