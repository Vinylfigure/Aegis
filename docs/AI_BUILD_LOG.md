# AI Build Log — Aegis

The record of how AI tools were used to build Aegis. Feeds the demo's AI-leverage
segment (PRD §13.8) and the explicitly-graded "AI leverage" criterion. Append entries
via the `ai-build-log` skill. **No secrets or non-public data ever appears here.**

**Tools in use:** Claude Code (autonomous build agent, in the Cursor terminal) · Cursor
(surgical edits, diffs, Tab) · `gcloud` CLI for GCP.

---

### 2026-06-13 — Build harness + deterministic skeleton + GCP bootstrap
- **Tool(s):** Claude Code (plan-mode design → implementation), Cursor (rules).
- **Where:** Scaffolded the `.claude/` harness (2 skills, 2 subagents, 3 hooks,
  settings.json), the Python skeleton (frozen `schema.py`, pure `verdict/engine.py` with
  all PRD §3 verdict examples), the shared `AGENTS.md` + `CLAUDE.md` + `.cursor/rules/`,
  and the idempotent `scripts/verify_gcp.sh` / `bootstrap_gcp.sh`.
- **Prompt (representative):** *"Architect the CLAUDE.md, subagents, skills, hooks and
  Cursor rules for Aegis from the PRD; keep it lean per §1; everything must run in GCP;
  verify and provision the GCP connection."*
- **Validated / corrected:**
  - Confirmed the Claude Code **hooks schema** against code.claude.com/docs/en/hooks
    before writing `settings.json` (matcher groups, stdin JSON, exit-2 blocking) rather
    than trusting recall.
  - Caught that **Looker Studio / BQ-BI cannot satisfy** the dashboard's live WORM-pull +
    hash-reverify requirement (PRD §8) — so the dashboard must execute Python; recorded
    Streamlit vs FastAPI as an open decision instead of silently picking a BI tool.
  - The 23-case verdict suite passes and ruff is clean; hooks were unit-tested by piping
    JSON (mutating gcloud → blocked, secret read → blocked, read-only → allowed).
- **Risk mitigated:** *Hallucinated/destructive `gcloud` commands and secret leakage* —
  the biggest AI risks in an infra build. Mitigation is **architectural, not trust-based**:
  the PreToolUse hook blocks ad-hoc cloud mutations (infra changes only via the reviewed
  `bootstrap_gcp.sh`) and blocks any read of secret files; the Stop hook keeps a task open
  until the determinism suite is green. This is the same "AI-risk made architectural" story
  as the zero-LLM runtime.
- **Bucket Lock safety:** AI flagged (and the script enforces) that Bucket Lock is one-way —
  `bootstrap_gcp.sh` never locks retention; the locked-immutability demo runs on a
  throwaway short-retention bucket.
- **Keep / improve:** *Keep* — verifying the hooks doc + unit-testing hooks before relying
  on them. *Improve* — replace the inline-regex secret scan in `post_tool_use.py` with real
  gitleaks at commit time once the repo starts taking commits.

### 2026-06-13 — GCP provisioning unblocked (billing)
- **Tool(s):** Claude Code + `gcloud`.
- **Where:** `bootstrap_gcp.sh` against project `aegis-8472`.
- **Validated / corrected:** First run failed with `billing-enabled` precondition. Rather
  than guess, queried `gcloud billing accounts list` / `projects describe` and found an
  open billing account that wasn't linked to the project; linked it, then the idempotent
  bootstrap completed (6 APIs, evidence bucket, BQ dataset, Pub/Sub topic, 2 SoD SAs).
- **Risk mitigated:** Acting on an assumed state — verified billing via read-only calls
  before and after linking instead of blindly retrying.
- **Keep / improve:** *Keep* — read-only verify before/after every mutation. *Improve* —
  have bootstrap pre-check billing and print the exact link command on failure.

### 2026-06-13 — Pass 0: keyless GitHub→GCP CI/CD spine
- **Tool(s):** Claude Code + `gcloud` + `gh`; GitHub Actions.
- **Where:** Seeded `github.com/Vinylfigure/Aegis` (first commit on `main`), `scripts/bootstrap_cicd.sh`
  (Artifact Registry, deploy SA, Workload Identity Pool/provider), and CI/CD workflows; opened PR #1.
- **Prompt (representative):** *"Set up the methodology: code in GitHub, automations/UI run in
  GCP, deploy keyless via WIF/OIDC, prove it with a smoke Cloud Run Job."*
- **Validated / corrected:**
  - **SA propagation race** — `add-iam-policy-binding` failed with "service account does not exist"
    immediately after creating it; re-ran the idempotent script after a short wait (eventual
    consistency, not a real error).
  - **CI gitleaks 403** — first CI run failed because the workflow `GITHUB_TOKEN` lacked
    `pull-requests: read`; added the permission (pytest + ruff had already passed — only the
    secret-scan step was affected). Fixed → CI green.
  - Verified the keyless path on GCP: Cloud Run Job + Artifact Registry image both created/run by
    `aegis-deployer@` via OIDC; **zero SA-key files** in the repo.
- **Risk mitigated:** *Long-lived credentials leaking via CI* — the single biggest CI/CD risk.
  Mitigation: **no key is ever minted** — GitHub authenticates to GCP via Workload Identity
  Federation, with an attribute condition restricting impersonation to `Vinylfigure/Aegis` only.
- **Keep / improve:** *Keep* — branch→PR→CI-gate→merge with CI mirroring the local hooks.
  *Improve* — add a short retry/wait in bootstrap scripts around freshly-created SAs to absorb
  IAM propagation.
