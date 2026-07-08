# Aegis — Technical Exercise Prep & Demo Master Guide

> Single study doc for the live technical exercise. Pairs with the operator HTML in
> `docs/demo/` (`aegis-practice-guide.html`, `aegis-demo-day.html`, `aegis-demo-control.html`)
> and the runbook `docs/DEMO_RUNBOOK.md`. Everything here is grounded in the current code.

---

## 0. TL;DR — what Aegis is, in one breath

Aegis is a **deterministic, LLM-free GCP compliance-evidence platform**. It continuously
collects **control-tagged, immutable** evidence for two controls across a whole GCP org,
proves its own **completeness and accuracy**, and lets an auditor **sample any
project/region/time** and **re-perform** the verdict from the raw observation. The thesis:
**it is an evidence pipeline, not a posture scanner.** The differentiators are immutable
(WORM) evidence, two-source reconciliation, per-record hash re-performance, and
**UNKNOWN as a first-class verdict** (loss of visibility is never a silent PASS).

---

## 1. The exercise & how Aegis answers it

**Scenario:** Compliance Engineer at a FedRAMP High + SOC 2 Type II SaaS ("Crypto Widget"),
building automated evidence collection that stays current across a global, multi-project,
multi-region GCP footprint so that **whatever an auditor samples, the evidence is present,
current, and defensible.**

**The two required controls (and where each is evidenced):**

| Required control | Aegis collector | Control IDs / verdicts |
|---|---|---|
| **Audit Logging & Log Retention Integrity** | `src/aegis/collectors/audit_logging.py` | AU-2, AU-3, AU-5(2), AU-6(sink), AU-9(3), AU-9(4), AU-11, SC-28(1), SI-4, data_access |
| **Backup & Restore Validation** | `src/aegis/collectors/backup_restore.py` | CP-9 (enrollment/posture/freshness/retention), CP-9(2) restore, CP-9(8) encryption, CP-6 offsite |

**Global requirements → how Aegis meets them:**
- *Org-wide discovery (new projects/regions auto-picked-up)* → Cloud Asset Inventory feed +
  hourly full sweep over a **boundary folder** (see §8).
- *Evidence freshness (continuous, not one-off)* → event-driven scoped runs + hourly cron.
- *Error checking & alerting* → transition-only Pub/Sub→Chat alerts; UNKNOWN on any read failure.
- *Durable evidence supporting sampling over time* → WORM GCS (Bucket Lock) + per-record
  SHA-256, BigQuery index for navigation, dashboard sampling that re-verifies hashes live.

**AI-build rubric (graded):** see §6 and `docs/AI_BUILD_LOG.md`.

---

## 2. Architecture & the 5 non-negotiables

**The five rules that bind the whole system (from `AGENTS.md`):**
1. **Zero LLM in the runtime.** Discovery, collection, verdicts are deterministic Python.
   AI was build-time only. No model call is ever on the evidence/verdict path.
2. **Collectors are READ-ONLY & idempotent.** Only `get`/`list`/`describe`. Never mutate.
3. **Verdicts are PURE functions of `raw_observation`.** No I/O, clock, randomness, globals.
   Recomputable at read time. Frozen in `src/aegis/verdict/engine.py`.
4. **UNKNOWN is first-class, never silent.** Any permission/API error → UNKNOWN, never PASS.
   High-severity; alerts; counts against completeness.
5. **The evidence schema is FROZEN** (`src/aegis/schema.py`, `schema_version 1.0`). Bump +
   migrate, never break silently.

Plus: **no SA keys / secrets** (Workload Identity / attached SA; CI via WIF/OIDC), and
**everything runs in GCP** (collectors → Cloud Run Jobs; dashboard → Cloud Run Service).

**Run lifecycle (one collector run):**
```
Cloud Scheduler (hourly) + CAI feed → Pub/Sub → Cloud Run Job (python -m aegis.run):
 1 DISCOVERY  (deterministic CAI, boundary-scoped) — projects/SQL/disks/sinks/buckets
 2 COLLECTORS (read-only, idempotent)              — emit raw_observation
 3 VERDICT    (pure fn: raw → PASS/FAIL/UNKNOWN/FINDING)
 4 EVIDENCE WRITE → WORM GCS (SHA-256 each record)
 5 RECONCILE  (CAI vs list-API — two-source completeness)
 6 RUN DIGEST (hash of sorted record-hashes; chains prior digest)
 7 INDEX → BigQuery (navigation only, non-authoritative)
 8 ALERT      (transitions into FAIL/UNKNOWN/FINDING → Pub/Sub → Google Chat)
```
**Run states:** `complete` (0 unaccounted), `incomplete` (≥1 unaccounted → run FAIL + alert),
`partial` (finished with N UNKNOWN → alert).

**GCP target:** project `aegis-8472`, org `681788728139`, region `europe-west1`, boundary
folder `61123933329`. Fleet: A `aegis-8472` (audit ON / backups ON), B `aegis-app-noaudit-8472`
(audit OFF / backups ON), C `aegis-app-nobackup-8472` (audit ON / backups OFF).

---

## 3. Evidence schema & verdict model

Every fact is one immutable **EvidenceRecord** (`src/aegis/schema.py`). Key fields:
`schema_version, run_id, control_id, framework_refs[], resource{project,region,type,id},
collected_at, collector_version, policy_version, source_endpoint, raw_observation,
assessment, reason, record_hash (SHA-256 of raw+endpoint+timestamp)`.

Per run also: **ReconciliationRecord** (population_by_source CAI vs list_api, delta, boundary,
unenrolled_findings) and **RunDigestRecord** (run_digest, prev_run_digest, record_count).

**Verdict model (stable across all controls):**
- **PASS** — config satisfies the control parameter.
- **FAIL** — config violates it (reason names the parameter).
- **UNKNOWN** — could not observe (permission/API error). Never silent PASS; alerts;
  counts against completeness. (`_is_error` → any `{"error":…}` or 401/403/429 → UNKNOWN.)
- **FINDING** — backup-eligible-but-unenrolled resource (alerts, not a run-FAIL).

Every verdict carries a non-empty `reason`. Re-performance: the dashboard recomputes the
verdict from the WORM object's `raw_observation` and re-checks the SHA-256 — it never trusts
the BigQuery copy.

---

## 4. Control coverage (3-way reconciled: collector ↔ verdict ↔ dashboard)

Both required controls are **fully covered** end-to-end. (CM-5 was intentionally descoped —
it was an orphaned dashboard-catalog entry with no collector; now removed so the catalog
matches what is actually collected.)

**Collector 1 — Audit Logging & Retention Integrity**

| Control | Checks | PASS when |
|---|---|---|
| AU-2 | audit config present, no exemptions | auditConfigs present, no exemptedMembers |
| AU-3 | required event-class log types | ADMIN_READ/DATA_READ/DATA_WRITE enabled |
| data_access | regulated store has Data Access logging | eligible store has DATA_READ/WRITE on (label can't exempt) |
| AU-5(2) | logging-failure alert exists/routes | alert policy present |
| AU-6 (sink) | central export, no silent exclusion | aggregated sink, include_children, no exclusions |
| AU-9(3) | integrity of evidence | per-record hash re-verifies AND bucket locked |
| AU-9(4) | access restricted to privileged set | members ⊆ privileged ∪ system principals |
| AU-11 | retention ≥365d AND immutable | ≥365d AND retention-locked |
| SC-28(1) | encryption at rest | FIPS-validated per org param (CMEK if required) |
| SI-4 | high-risk-change detection rules | all required log-based metrics present |

**Collector 2 — Backup & Restore Validation**

| Control | Checks | PASS when |
|---|---|---|
| CP-9 enrollment | type-eligible has backups | backup config enabled (else FINDING) |
| CP-9 posture | ≥3 copies/≥1 online OR alt | (copies≥3 ∧ online≥1 ∧ cadence) OR (automated ∧ pitr ∧ cross/dual/multi-region) |
| CP-9 freshness | RPO/PITR currency | age ≤ RPO OR PITR current |
| backup_retention | retention count | retained ≥ required |
| CP-9(8) | backup encryption | FIPS per org key param |
| CP-6 offsite | region separation | backup_region ≠ primary_region |
| CP-9(2) restore | sampled restore + integrity | restore OK ∧ row-count invariant ∧ elapsed < SLA (UNKNOWN if row-count unverifiable) |

**The system's own control:** `completeness` (CAI vs list-API agree → delta 0) and
`enrollment` (eligible-but-unenrolled → FINDING). Dashboard surfaces exactly the controls
that have evidence (it iterates records, not the catalog).

---

## 5. Anticipated Q&A (with model answers)

**Q: How do you know nothing was skipped / missed?**
Two-source reconciliation: every run enumerates the population twice — Cloud Asset Inventory
and the live list APIs — and they must agree (delta 0). Any disagreement makes the run
`incomplete`, which is a run-level FAIL that alerts. A missed resource is itself a finding,
never a silent gap. Plus the hourly full sweep is a backstop for any missed feed event.

**Q: What if someone revokes the collector's access to hide a failure?**
That's the headline beat. We record **UNKNOWN**, never a synthesized PASS, and fire a
high-severity loss-of-visibility alert. `_is_error` forces any permission/API error to
UNKNOWN in the pure verdict — there is no code path from "couldn't read" to "PASS".

**Q: Tamper-evident or tamper-proof?**
Honestly **tamper-evident**, not tamper-proof. Evidence is WORM (GCS Bucket Lock, ≥365d,
locked), each record carries a SHA-256 that re-verifies on read, and the run digest chains
the prior run. The residual trust is the collector SA as a "trusted root" — closing that is
the KMS/HSM-signing extension (§7). I'd rather state the boundary than over-claim.

**Q: Why no LLM at runtime?**
Determinism and defensibility. A verdict must be a pure function of the observation,
re-performable by an auditor, with zero "did the model skip a project / hallucinate a PASS"
attack surface. AI built the system (fast); it does not run it. (Optional read-only AI for
auditor self-service is a documented extension, kept off the collection path.)

**Q: How does auditor sampling work?**
The dashboard's sampling view filters by control × project × resource-type × status × date,
pulls the actual WORM object, recomputes its SHA-256 live (`hash_ok` shown before any
verdict), and recomputes the verdict from `raw_observation`. Nothing is served from a cache
or trusted from BigQuery.

**Q: Are the alerts noisy? Won't every run re-alert?**
No — alerts are **transition-only**. `compute_transitions()` alerts only on a change *into*
FAIL/UNKNOWN/FINDING. Steady state is silent; recovery (→PASS) is silent. Prior state is the
per-(control, resource_type, resource_id) latest across **all** prior runs, so interleaved
scoped runs don't create false storms. (See §9.)

**Q: A new project/region/resource appears — what happens?**
Auto-discovery. The CAI feed fires a scoped run within ~120s; the hourly sweep is the floor.
No per-resource config — enrollment is type-driven. (See §8.)

**Q: How does this scale to 10×?**
Event-driven scoped runs (debounced) instead of full sweeps per change; bounded batch with
backoff on rate limits (still-unreadable → UNKNOWN, never dropped); BigQuery for navigation;
WORM for authority. The bottlenecks at scale are API quota (handled by backoff) and run
fan-out (handled by scoping + the hourly floor).

**Q: How do you handle backup restore on camera (it takes ~15 min)?**
The restore is a **pre-run** record produced by `scripts/restore_harness.sh` (restore →
row-count integrity invariant → teardown). The collector ingests that JSON. If the row count
can't be verified, it's **UNKNOWN**, never a "db-present" PASS. Today it's an honest UNKNOWN;
a full automated harness is an extension.

---

## 6. The AI build story (graded — keep tight)

**Tools:** Claude Code (autonomous build agent, parallel sub-agents in git worktrees +
an independent `verifier` sub-agent for build-time SoD) + Cursor (surgical edits) + `gcloud`.

**2–3 real prompts (from `docs/AI_BUILD_LOG.md`):**
- *"In isolated worktrees, implement these 3 disjoint chunks… errors → UNKNOWN never dropped,
  lazy GCP imports so CI needs no SDKs; then run it live."*
- *"Make collection event-driven AND scale-safe at 20×: don't run per event — debounce +
  scope to the changed asset."*
- *"Confirm outstanding tasks before we build the dashboard."* (Caught a malformed deploy step.)

**What AI got wrong and we caught (validation > acceptance):**
- Hallucinated client path `logging_v2.ConfigServiceV2Client` — caught on first live run.
- 403 on IAM read → empty member set → false AU-9(4) PASS — verifier caught it; fixed to
  propagate the error → UNKNOWN. (Same loss-of-visibility bug class also caught on SQL
  freshness and restore row-count.)
- `gcloud sql instances patch --update-labels` is beta-only, not GA — caught by *running* it.
- `sqladmin` exposes `backupRuns()` not `backups()` — diagnosed by pulling the actual WORM
  object's `raw_observation.detail`.

**One AI risk mitigated:** AI "fixing" results by making checks pass / hallucinated mutations
→ architectural guardrails: PreToolUse hook blocks ad-hoc cloud mutations and secret reads;
PostToolUse runs the verdict suite + secret scan; an independent verifier audits purity /
re-performance / UNKNOWN before merge. Every change pulled toward **truth, not green**.

**One workflow improvement with more time:** push more of the build-time SoD into CI (the
verifier as a required gate) and add property-based tests for the pure verdicts.

---

## 7. If we had more time (extensions — from PRD §7)

- **KMS/HSM signing of records** — removes the collector-as-trusted-root assumption (AU-10
  non-repudiation). The single biggest integrity upgrade.
- **Run-digest chain verification** — ordered ledger across runs (Bucket Lock already blocks
  backfill; marginal, with an honest caveat).
- **Tiered RPO via a `backup-tier` label** — per-system recovery objectives vs one policy RPO.
- **Change-management correlation (CC8.1 / CM)** — tie high-risk audit events to a change ticket/PR.
- **Full automated restore harness** across Compute disk + GKE (today: sampled Cloud SQL).
- **Drift detection** — live CAI state vs Terraform state.
- **Native FedRAMP 20x KSI output** alongside the Rev5 mapping.
- **Optional read-only AI layer** — MCP query server for auditor self-service + alert triage,
  human-invoked, off the collection path (preserves the LLM-free runtime).
- **Type+environment eligibility floor for Data Access** (today label-driven; unlabeled
  regulated stores are an honestly-disclosed blind spot).

---

## 8. Add a resource → auto-discovery (operator runbook)

**Two mechanisms:**
- **Event-driven (real-time):** CAI feed watches `storage Bucket`, `logging LogSink`,
  `sqladmin Instance`, `compute Disk`, `resourcemanager Project` across the boundary →
  Pub/Sub → `aegis-trigger` (Cloud Run) debounces ~120s → fires a **scoped** collector run on
  just the changed asset. (`scripts/bootstrap_scheduler.sh` creates the feed;
  `scripts/bootstrap_trigger.sh` wires the push subscription; `src/aegis/trigger/__init__.py`.)
- **Scheduled full sweep (floor):** Cloud Scheduler runs the collector hourly (`0 * * * *`)
  over the whole boundary — the completeness backstop.

**Discovery scope:** the boundary **folder** (`config.boundary_scope()` → `folders/<id>`,
else the whole org), narrowed to `AEGIS_PROJECTS` when set (`src/aegis/run.py`).

**Add a new resource (live demo):**
```bash
bash scripts/demo_mutate.sh new_resource_disk apply   # unscheduled disk — seconds (fast beat)
bash scripts/demo_mutate.sh new_resource apply        # --no-backup Cloud SQL — minutes (start early)
```
Expect within the debounce window: `CP-9 | aegis-demo-newdisk: ABSENT → FINDING` /
`CP-9 | aegis-demo-newsql: ABSENT → FAIL`. Revert **deletes** the resource.
Verify:
```bash
bq query --use_legacy_sql=false "SELECT control_id, resource_id, assessment, run_id \
FROM \`aegis-8472.aegis_evidence.evidence\` WHERE resource_id LIKE '%newdisk%' \
ORDER BY run_id DESC LIMIT 5"
```
Then clear-cache the dashboard → the resource appears in **Asset inventory** and
**Coverage & discovery** (first-seen).

**Add a new project to the boundary:**
1. `gcloud projects create <id> --folder=61123933329`
2. Link billing + `gcloud services enable …` (Cloud SQL/Compute/Logging/CAI/…).
3. **No IAM step** — the collector's read roles are granted at the **folder** level, so any
   project in the folder inherits them. (This is also why the loss-of-visibility beat needs an
   IAM **Deny** policy, not a role revoke — see §9.)
4. Next feed event or hourly sweep enumerates it; evidence appears with no per-project config.

---

## 9. Alerting: transition-only (verified)

**This is correct in code — you can state it confidently.**
- `compute_transitions(prev, curr)` (`src/aegis/alerting/__init__.py`): for each key, if
  `to == frm` → skip (steady state, **no alert**); if `to` not in {FAIL,UNKNOWN,FINDING} →
  skip (recovery / new PASS, **silent**). Only changes *into* an alerting state alert.
- Prior state (`_load_prev_state`, `src/aegis/run.py`) is the **latest per
  (control_id, resource_type, resource_id) across ALL prior runs** — so interleaved scoped
  runs never produce false ABSENT→FAIL storms or miss transitions.
- `alert_transitions(...)` is a **no-op when the transition list is empty** (nothing to say).
- Tests: `tests/alerting/test_transitions.py` covers steady-FAIL → no alert, FAIL→UNKNOWN →
  alert, recovery FAIL→PASS → silent, new PASS → silent, scoped-run isolation, FINDING cases.

**Demo implication:** re-running the collector while a verdict is steady is **silent**; every
revert is **silent**. "No new Chat alert" during steady state is correct behaviour. The
**current** state always lives on the dashboard; **Chat shows events**.

**Dashboard currency:** `data.latest_records()` selects `MAX(run_id)` per
(control, project, region, resource). Navigation reads are cached `ttl=300` (5 min) — use the
sidebar **"Refresh (clear cache)"** button after a run. BigQuery streaming insert lag is
~1–2s, so wait a beat before refreshing. Hash re-verification on sample is **never cached**.

---

## 10. Demo walkthrough (smooth-run checklist + loop)

**Two identities:** read-only viewer (the browser you screen-share) + admin operator
(your terminal, not mirrored — runs `demo_mutate.sh` and forces runs).

**Pre-flight (do all before going live):**
1. Fleet bootstrapped (A/B/C, mixed posture) + boundary folder set.
2. **Demo test SA exists:**
   `gcloud iam service-accounts describe aegis-demo-tester@aegis-8472.iam.gserviceaccount.com --project aegis-8472`
   (created by `bootstrap_targets.sh`; required for `au2_exempt` + `au94_iam`).
3. **Rehearse the headline (`lov_unknown`)** — it uses an **IAM Deny** policy on
   `aegis-app-nobackup-8472`; confirm it actually flips to UNKNOWN in your environment (IAM
   Deny can take minutes — apply early or leave it applied and show the steady UNKNOWN).
4. Baseline collector run executed **twice** (past cold-start — every control has a prior verdict).
5. Google Chat space visible; verify the collector job mounts the webhook:
   `gcloud run jobs describe aegis-collector --region europe-west1 --project aegis-8472 --format=yaml | grep -i webhook`
6. `gcloud config get-value project` → `aegis-8472`.
7. Dashboard proxy up in a side terminal:
   `gcloud run services proxy aegis-dashboard --region europe-west1 --port 8080` → open
   `http://localhost:8080` in the viewer browser.

**The loop (per beat):**
```
bash scripts/demo_mutate.sh <beat> apply
gcloud run jobs execute aegis-collector --region europe-west1 --project aegis-8472
# wait ~2-3s → Chat alert lands → dashboard "Refresh (clear cache)" → tile flips → narrate
bash scripts/demo_mutate.sh <beat> revert      # recovery is SILENT — confirm on dashboard, not Chat
gcloud run jobs execute aegis-collector --region europe-west1 --project aegis-8472
```

**Recommended beat order:**
1. `cp9_backups` — warm-up, PASS→FAIL (real config change, evidenced in seconds).
2. `au2_exempt` — PASS→FAIL **plus** a real-time detective alert (two independent signals).
3. **`lov_unknown` — HEADLINE**, FAIL→UNKNOWN (loss of visibility; apply early per §9/pre-flight).
4. Optional: `au3_logtype`, `au6_exclusion`, `au94_iam`, `au11_retention`, `cp6_colocate`, `si4_metric`.
5. Parity/auto-enroll: `cp9_disk` (→FINDING), `new_resource_disk` (fast), `new_resource` (slow — start early).

**Ordering constraints:**
- `cp9_backups` ↔ `cp6_colocate` share `aegis-sql-demo`; `cp6_colocate` needs backups ON —
  never run it while `cp9_backups` is applied. Revert one before the other.
- `si4_metric` (deletes a log-metric) and `au11_retention` (creates a throwaway bucket) are
  **not** auto-triggered by the CAI feed → force a full run after applying (the loop already does).
- `lov_unknown` is now targeted at `aegis-app-nobackup-8472` (CP-9 FAIL) for a true FAIL→UNKNOWN.

**Three live signals to point at every beat:** Chat transition · BigQuery row · dashboard tile.

---

## 11. Script audit (what to run; what mutates)

| Script | Purpose | Mutates cloud | Notes |
|---|---|---|---|
| `verify_gcp.sh` | read-only health check | No | safe anytime |
| `bootstrap_gcp.sh` | host: APIs, evidence bucket, BQ, topic, SoD SAs | Yes | idempotent, no keys |
| `bootstrap_org.sh` | org viewers, central log bucket (unlocked), org sink | Yes | now defaults log-admin to current account |
| `bootstrap_fleet.sh` | boundary folder + projects B/C, mixed posture, folder-level collector read | Yes | non-reversible folder move; run `teardown_fleet_grants.sh` after |
| `bootstrap_targets.sh` | host demo targets: audit configs, region-2 bucket, metrics, alert policies, **+ demo test SA** | Yes | needs `jq` |
| `bootstrap_backup_targets.sh` | host Cloud SQL + seeded table + disk + snapshot schedule | Yes | idempotent |
| `bootstrap_run_iam.sh` | runtime IAM for collector/scheduler/trigger | Yes | least-privilege |
| `bootstrap_scheduler.sh` | hourly Cloud Scheduler + CAI feed | Yes | `0 * * * *` |
| `bootstrap_trigger.sh` | Pub/Sub push → `aegis-trigger` | Yes | needs deployed service |
| `lock_evidence_bucket.sh` | one-way Bucket Lock on evidence bucket | Yes (ONE-WAY) | irreversible — central bucket left unlocked on purpose |
| `restore_harness.sh` | CP-9(2) pre-run restore + integrity invariant | Yes (temp instances) | pre-run, not on-camera |
| `demo_mutate.sh` | the 12 live beats (apply/revert) | Yes (scoped) | named test principals only; guards real buckets |
| `teardown_fleet_grants.sh` | revoke elevated grants after fleet provisioning | Yes | idempotent |

**Demo-breaking issues found and fixed in this pass:**
- ✅ `aegis-demo-tester` SA is now created by `bootstrap_targets.sh` (was missing → `au2_exempt`/`au94_iam` would fail).
- ✅ `lov_unknown` retargeted to `aegis-app-nobackup-8472` (genuine CP-9 FAIL) and switched
  from a no-op project-level role revoke to a **project-scoped IAM Deny policy** that actually
  blinds the collector despite the folder-inherited grant.
- ✅ `si4_metric` / `au11_retention` documented as not-auto-triggered (force a full run).
- ✅ Orphaned CM-5 removed from the dashboard catalog so it matches what is collected.

**Run the tests:** `.venv/bin/python -m pytest -q` (currently **224 passed**).

---

## 12. Troubleshooting (live)

- **Dashboard shows old verdict** → click **"Refresh (clear cache)"** (5-min cache); wait
  ~2–3s after the run for BigQuery streaming insert.
- **No Chat alert on a beat** → expected if the verdict was already in that state (steady) or
  it's a revert (recovery is silent). If genuinely missing on a *new* FAIL, check the webhook
  is mounted (pre-flight #5) and that you forced a run.
- **Beat didn't flip** → for `si4_metric`/`au11_retention` force a *full* run (not just the
  feed); confirm the resource is inside the boundary / `AEGIS_PROJECTS`.
- **`lov_unknown` not flipping to UNKNOWN** → IAM Deny propagation; apply earlier, re-run,
  and verify the deny policy exists:
  `gcloud iam policies list-revisions aegis-lov-deny --attachment-point='cloudresourcemanager.googleapis.com/projects/aegis-app-nobackup-8472' --kind=denypolicies`.
- **`au2_exempt`/`au94_iam` error on the test SA** → create it (pre-flight #2).
- **Restore record** → it's a pre-run from `restore_harness.sh`; show the stored record, don't
  run the restore live.

---

### Key files
- Specs: `Technical Exercise Instructions.md`, `Aegis_PRD.md`, `AGENTS.md`,
  `Aegis_Control_Coverage_Matrix.md`.
- Core: `src/aegis/{schema.py, run.py, verdict/engine.py, collectors/*, evidence/*,
  alerting/__init__.py, trigger/__init__.py, dashboard/*}`.
- Demo: `scripts/demo_mutate.sh`, `docs/DEMO_RUNBOOK.md`, `docs/demo/*.html`,
  `docs/AI_BUILD_LOG.md`.
- Tests: `tests/verdict/`, `tests/alerting/test_transitions.py`, `tests/dashboard/`,
  `tests/evidence/`.
