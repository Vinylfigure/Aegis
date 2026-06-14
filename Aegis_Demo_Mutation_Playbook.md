# Aegis — Demo Mutation Playbook

*The second screen for the live demo. For **every element Aegis logs**, this is the on-camera edit that flips the evidence record and (where applicable) fires a Google Chat alert — plus the revert. Built from `Working_Assumptions` so the things you said you're logging for are all provably demonstrable. Drives §13.4 of the PRD.*

> **gcloud syntax caveat:** the commands below are **illustrative** — exact flag spelling varies by resource/engine and I haven't run them against your org. Validate each against `gcloud … --help` / `docs.cloud.google.com` while you build, and bake the working form into a `demo/` script with a matching `revert.sh`.

---

## How to use this

- **Pre-flight:** one **baseline all-green run** already in the WORM bucket + BigQuery index; the **pre-run Cloud SQL restore record** already generated; **every revert scripted** (`revert.sh`) so you're never improvising a rollback on camera.
- **Alert model reminder:** Chat carries **transitions**, not levels — each edit below should produce a *new/changed* FAIL or UNKNOWN transition, threaded per run, deep-linked to the dashboard. (First-run has no prior state — run the baseline twice before the demo so you're past cold-start.)
- **Cadence:** trigger a run (or rely on the CAI feed → Pub/Sub for resource edits) after each mutation; for config-only edits not covered by the asset feed, use the manual run trigger. Narrate: *edit → run → record flips → alert lands → revert*.
- **Irreversible ops:** Bucket Lock and KMS key-version destroy are one-way (see bottom). Demo immutability on a **throwaway bucket with a 1-hour locked retention**, never your real evidence bucket.

---

## 1. Collector 1 — Audit Logging & Retention Integrity

| Element logged | Live edit (illustrative) | Expected: verdict + evidence record | Google Chat alert | Revert |
|---|---|---|---|---|
| **Audit logging enabled / no exemptions** (AU-2) | Add an exempted member to a project's `auditConfigs`: `gcloud projects get-iam-policy P --format=json > p.json` → add `exemptedMembers:["user:x@…"]` → `gcloud projects set-iam-policy P p.json` | **PASS→FAIL**; audit-config snapshot shows the exemption | High-risk change (auditConfigDeltas) + new FAIL | `set-iam-policy` with the saved clean `p.json` |
| **Data Access logging on eligible store** (AU-2) | Turn off `DATA_READ`/`DATA_WRITE` for an **eligible-by-type** store's service in `auditConfigs` | **PASS→FAIL** (not a finding — label can't exempt an eligible store); per-store data-access-config record | new FAIL | restore the auditConfig |
| **Data Access label narrows (not exempts)** (AU-2) | Add `data-classification=regulated` to a newly-created eligible store → run | discovery auto-scopes it; record appears in next run (shows the label *narrowing within* the eligible floor) | n/a (additive) | delete the test store |
| **Logs exported, no silent exclusion** (AU-6(3/4), AU-9(2)) | Add an exclusion to the org sink: `gcloud logging sinks update ORG_SINK --organization=ORG --add-exclusion=name=demo,filter='resource.type=gce_instance'` | **PASS→FAIL**; sink-config record shows the unexpected exclusion + `include_children` | new FAIL (export completeness) | `--remove-exclusion=demo` |
| **Sink not deleted** (SI-4/CA-7 detection) | `gcloud logging sinks delete TMP_SINK` (a throwaway secondary sink, *not* the org sink) | high-risk-change detection record | **`sinks.delete` high-severity alert** | recreate the throwaway sink |
| **Retention ≥ 365d** (AU-11) | Lower destination retention on an **unlocked** demo bucket: `gcloud storage buckets update gs://demo --retention-period=30d` | **PASS→FAIL** (`30d < 365d`); retention record | new FAIL | `--retention-period=365d` |
| **Immutability / WORM locked** (AU-9, SC-28) | On the throwaway bucket: set short retention, then `gcloud storage buckets update gs://demo-lock --lock-retention-period` → then *try* to lower it | shows **locked: true**; the lower-retention attempt is **refused live** (proves WORM) | n/a (this is a positive proof, not a FAIL) | none — let the 1h retention age out; bucket is disposable |
| **Access restricted to subset** (AU-9(4)) | Broaden IAM on the evidence/log bucket: `gcloud storage buckets add-iam-policy-binding gs://evidence --member=user:x@… --role=roles/storage.objectViewer` | **PASS→FAIL** (read access ⊄ defined privileged set); IAM-on-logs record | new FAIL | `remove-iam-policy-binding` |
| **IAM access-grant detection** (SI-4/CA-7 — *your assumptions-doc question: yes*) | Grant a role at project level: `gcloud projects add-iam-policy-binding P --member=user:x@… --role=roles/editor` | high-risk-change detection record | **IAM-grant high-severity alert** | `remove-iam-policy-binding` |
| **Crypto at rest / FIPS / CMEK** (SC-28(1), SC-13) | (Provision-time) show a resource created with Google-managed keys where the org param requires CMEK | **FAIL** on collection; crypto record (FIPS status, key type, protection level) | new FAIL | delete the mismatched resource |
| **Logging-failure / capacity alerting exists** (AU-5, AU-5(2)) | Delete (or disable) the log-based metric / alert policy that watches export failure | **PASS→FAIL** (real-time alert policy absent); alert-config record | new FAIL (control-self-monitoring gap) | recreate the alert policy |

---

## 2. Collector 2 — Backup & Restore Validation

*Scope per assumptions doc: Cloud SQL + Compute Engine. Restore = pre-run record (Cloud SQL), live kickoff optional.*

| Element logged | Live edit (illustrative) | Expected: verdict + evidence record | Google Chat alert | Revert |
|---|---|---|---|---|
| **Backups exist / copy posture** (CP-9(a)) | Disable Cloud SQL automated backups: `gcloud sql instances patch INST --no-backup` | **PASS→FAIL** (no backup config; neither ≥3-copies nor equivalent-alternative); backup-config record | new FAIL | `--backup-start-time=…` (re-enable) |
| **Equivalent-alternative posture** (CP-9(a)) | Turn off PITR on an instance that relied on it: `gcloud sql instances patch INST --no-enable-point-in-time-recovery` (Postgres) / `--no-enable-bin-log` (MySQL) | **PASS→FAIL** if it drops below both ≥3-copies *and* equivalent-alternative; record shows `pitr:false` | new FAIL | re-enable PITR |
| **RPO / freshness (PITR-aware)** (CP-9, CP-6(2)) | Let last backup age past RPO **with PITR off** (or simulate by setting RPO threshold tighter for the demo) | **PASS→FAIL** (stale beyond RPO, no current recovery point); freshness record | new FAIL | re-enable PITR / trigger a fresh backup |
| **Retention** (CP-9, SI-12) | Reduce backup retention: `gcloud sql instances patch INST --backup-retention-count=1` | **PASS→FAIL** if below required; retention record | new FAIL (retention-change detection) | raise retention back |
| **Encryption** (CP-9(8), SC-28) | Show a disk/instance with Google-managed key where CMEK is required | **FAIL**; encryption record (FIPS status, key type, CMEK ref) | new FAIL | n/a (illustrative resource) |
| **Compute backups** (CP-9(a)) | Detach the snapshot schedule from a disk: `gcloud compute disks remove-resource-policies DISK --resource-policies=SCHED --zone=Z` | **PASS→FAIL** (disk now unprotected); backup-config record | new FAIL | `add-resource-policies` |
| **Offsite / region-separated** (CP-6, CP-9(5)) | Point a backup/snapshot destination at the **same** region as primary | **PASS→FAIL** (co-located); location record | new FAIL | restore cross-region destination |
| **Restore actually works** (CP-9(1)/(2), A1.3) | *Pre-run* restore record shown; optionally `gcloud sql instances clone`/restore-backup to a temp instance live and revisit | **PASS** (restore success + row-count/checksum invariant + elapsed<SLA); restore-test record | n/a (positive) | teardown temp instance (mind KMS key-version note) |
| **Backup-failure stays open** (A1.2 corrective) | Disable backups (above), let a run record the FAIL, then re-enable | FAIL **opens** and stays open until a subsequent in-RPO success/ticket closes it | escalation if open beyond RPO | re-enable → next success closes it |

---

## 3. Completeness, Discovery & Reliability — the evidence-system's own control

*This is the "did you miss a project/region?" and "what happens when collection breaks?" segment. It's the differentiator — give it real airtime.*

| Element logged | Live edit (illustrative) | Expected: verdict + evidence record | Google Chat alert | Revert |
|---|---|---|---|---|
| **Org-wide auto-discovery (new project)** | Create a project under the boundary folder (or move one in) | next run's reconciliation record shows the new project enrolled (CAI feed picked it up) — **no code change** | n/a (additive) | delete/move the project out |
| **Region not excluded** | Create an in-scope resource in a **new region** | reconciliation keyed by (project × region) shows the new region covered; a region with resources and **no record → run FAIL** | run-FAIL if uncovered | delete the resource |
| **Two-source completeness** | Induce a disagreement (e.g., revoke list-API access on one service so CAI sees a resource the list API doesn't) | reconciliation record: `cai:42, list_api:41, delta:1` → **run FAIL** (1 unaccounted) | incomplete-run alert | restore the read role |
| **Loss of visibility → UNKNOWN** (high-severity) | Revoke the collector SA's read on one project: `gcloud projects remove-iam-policy-binding P --member=serviceAccount:collector@… --role=roles/cloudsql.viewer` | verdict **FAIL→UNKNOWN** (never silently PASS); counts against completeness | **high-severity loss-of-visibility alert** (an attacker turning FAIL into UNKNOWN) | re-add the viewer role |
| **Rate-limit → backoff → UNKNOWN (never drop)** | Lower the bounded-concurrency / batch-size knob and force throttling (or stub a 429) | record shows retries/backoff; a resource still unreadable after retries → **UNKNOWN**, never omitted | UNKNOWN alert | restore the knob |
| **Run state: complete / incomplete / partial** | Combine any of the above | dashboard shows the run as `incomplete` (≥1 unaccounted) or `partial` (N UNKNOWN) — **never silently successful** | per-run digest | revert the inducing change |
| **Auditor historical sampling** | Pull a sample by control × project × date over the real ~2-day window | returns the **WORM object**; re-verify per-record hash + show **Bucket Lock state** (primary anti-tamper) | n/a | n/a |

---

## 4. One-way operations — safe demo substitutes

- **GCS Bucket Lock is irreversible.** A locked retention can't be shortened and the bucket can't be deleted until objects age out. **Never lock your real evidence bucket for a demo trick** — use a disposable `gs://aegis-demo-lock-<rand>` with a **1-hour** locked retention to prove the mechanism, then let it age out.
- **KMS key versions encrypting locked objects can't be destroyed until retention expires.** If your throwaway restore/instance uses CMEK, teardown of the key version will be blocked — use Google-managed keys (or a separate disposable key) for demo-only resources.
- **Org sink — don't delete the real one.** Demonstrate `sinks.delete` detection on a throwaway secondary sink; demonstrate the *exclusion* path on the real org sink (reversible).

---

## 5. Crosswalk back to `Working_Assumptions`

| Your assumption | Covered by | Decision applied |
|---|---|---|
| Alert on audit-log + backup config/actions | §1 (audit-config, sink, retention, IAM), §2 (all backup edits) | kept |
| *Open Q: alert on IAM access grants?* | §1 "IAM access-grant detection" | **Yes** — added to the high-risk-change set (SI-4/CA-7) |
| Data-access scoping via label, no content inspection | §1 "Data Access on eligible store" + "label narrows" | refined: label **narrows within** a type+environment eligibility floor (still no content inspection) — closes the mislabel hole |
| Backups for Cloud SQL + Compute | §2 (both engines) | kept |
| *Open Q: live test restore?* | §2 "Restore actually works" | **Pre-run record is load-bearing**; live kickoff optional — matches your lean and de-risks the demo |
| Encryption via Google's authorization, evidence customer config | §1/§2 crypto rows | kept; re-cited to SC-28/SC-13 (AU-9(3) is integrity, not encryption) |
| Alerts to Google Chat | all alert columns | kept; transitions-not-levels |
| *Open Q: 10x scale number* | PRD §13.8 | lead with per-resource fan-out reads + quotas (not the single CAI call); pick a concrete project/region count for the narrative |
