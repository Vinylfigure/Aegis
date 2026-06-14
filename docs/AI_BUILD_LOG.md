# AI Build Log — Aegis

The record of how AI tools were used to build Aegis. Feeds the demo's AI-leverage
segment (PRD §13.8) and the explicitly-graded "AI leverage" criterion. Append entries
via the `ai-build-log` skill. **No secrets or non-public data ever appears here.**

**Tools in use:** Claude Code (autonomous build agent, in the Cursor terminal) · Cursor
(surgical edits, diffs, Tab) · `gcloud` CLI for GCP.

---

### 2026-06-13 — Pass 1: Collector 1 end-to-end (git worktrees, hybrid-parallel)
- **Tool(s):** Claude Code orchestrating **3 parallel sub-agents in isolated git worktrees**
  (verdict extensions / pipeline core / infra scripts) + a `verifier` sub-agent (SoD audit),
  then serial integration; `gcloud`/`bq` for the live GCP run.
- **Where:** Built Collector 1 (Audit Logging & Retention) end-to-end: 5 new pure verdicts,
  WORM store + BQ index + reconcile + transition alerting, `run.py` orchestrator, CAI
  discovery, and two org/target bootstrap scripts. First real evidence landed in the WORM
  bucket + BigQuery; auditor sampling re-verifies the per-record hash on the fly.
- **Prompt (representative):** *"In isolated worktrees, implement these 3 disjoint chunks…
  errors → UNKNOWN never dropped, lazy GCP imports so CI needs no SDKs; then run it live."*
- **Validated / corrected — the AI-risk highlights (this is the demo §8 ammo):**
  1. **Independent `verifier` sub-agent caught a real defect:** a 403 on the bucket IAM read
     silently produced an empty member set → AU-9(4) **PASS**. That is exactly
     "loss-of-visibility-as-compliance." Fixed: the collector propagates `iam_error` and the
     verdict returns **UNKNOWN**. The build-time SoD (separate writer vs checker agent) paid off.
  2. **Hallucinated client path:** `google.cloud.logging_v2.ConfigServiceV2Client` doesn't
     exist — the GAPIC clients live under `logging_v2.services.*`. Caught on the first live run.
  3. **Missing runtime dep:** `alerting` imported `google-cloud-pubsub`, absent from
     `pyproject.toml`; the run's alert step failed (but was caught and did not abort the run,
     per the never-fail-the-run guard). Added the dep.
  4. **Disabled API:** AU-2 returned UNKNOWN because `cloudresourcemanager.googleapis.com`
     wasn't enabled — the design behaved correctly (UNKNOWN, never PASS). Enabled it →
     AU-2 flipped to PASS. A great illustration that UNKNOWN ≠ FAIL ≠ silent-pass.
  5. **GCP semantics:** an agent wrote `versioning + retention` on the same bucket; those are
     **mutually exclusive** in GCS — dropped versioning on the log-sink destination.
  6. **Wrong Monitoring mechanism:** metric-threshold alert conditions on brand-new log
     metrics gave "invalid metric/resource combination"; switched to **`conditionMatchedLog`**
     log-match policies (the correct primitive). Caught live, fixed, re-ran idempotently.
- **End-to-end proof:** live run = 6 PASS / 2 FAIL / 0 UNKNOWN, two-source completeness
  cai=list_api=13 (delta 0) → `complete`; sampling re-verifies the hash; a sink-exclusion
  mutation flipped AU-6 PASS→FAIL and fired exactly **1 transition** (steady FAILs and the
  AU-2 UNKNOWN→PASS recovery correctly did NOT alert).
- **Risk mitigated:** parallel-agent file conflicts — avoided by giving each agent an
  **isolated worktree** with disjoint file sets, so the three branches merged with zero conflicts.
- **Keep / improve:** *Keep* — adversarial `verifier` pass before merge; live run as the real
  integration test. *Improve* — pin GCP client import paths in a tiny smoke test so client-path
  hallucinations fail in CI, not on the first live run.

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
