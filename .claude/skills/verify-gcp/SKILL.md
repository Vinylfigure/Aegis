---
name: verify-gcp
description: Verify the Aegis GCP connection and (optionally) provision the demo infrastructure. Use when checking that gcloud is authenticated to project aegis-8472, confirming which APIs/resources exist, or bootstrapping APIs/bucket/dataset/topic/service-accounts.
---

# Verify (and provision) the GCP connection

Aegis targets project **`aegis-8472`** (org id from `AEGIS_ORG_ID`, see `.env.example`). Everything runs in GCP —
collectors as Cloud Run Jobs, dashboard as a Cloud Run Service. No localhost dependency.

## 1. Verify (read-only — always safe)

```bash
bash scripts/verify_gcp.sh
```

Confirms: active account, project state, enabled APIs, and existing
buckets/datasets/topics/service-accounts. Mutates nothing.

## 2. Provision (idempotent — re-runnable)

```bash
bash scripts/bootstrap_gcp.sh
```

Creates (no-op if already present): the 6 missing APIs (cloudasset, run,
cloudscheduler, pubsub, sqladmin, compute), a versioned evidence bucket with a 365d
retention policy that is **deliberately NOT locked**, the `aegis_evidence` BigQuery
dataset, the `aegis-runs` Pub/Sub topic, and two SoD service accounts
(`aegis-collector` = read-only + write-once; `aegis-admin` = lock authority).

## Guardrails (PRD §2, §9)
- **Bucket Lock is one-way.** `bootstrap_gcp.sh` never locks retention. The *locked*
  immutability demo runs live on a throwaway short-retention (≈1h) bucket.
- **No SA key JSON is ever downloaded** — runtime auth is the attached SA / Workload
  Identity; CI uses Workload Identity Federation (OIDC).
- The PreToolUse hook blocks ad-hoc `gcloud` mutations; infra changes go only through
  `scripts/bootstrap_gcp.sh`. To add a resource, edit that script — don't run raw
  mutating commands.

After provisioning, re-run `bash scripts/verify_gcp.sh` to confirm.
