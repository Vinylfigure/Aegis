# Aegis Live-Demo Kit

Operator-facing material for running the live "config change → evidence flips → alert fires →
revert" demo. **Everything here is read-only reference.** Nothing in this folder mutates GCP.

## The three files

| File | What it's for |
|---|---|
| [`aegis-practice-guide.html`](aegis-practice-guide.html) | Learn it. GCP navigation tutorial, two-identity setup, run/log-confirmation commands, and a detailed card per control (apply · console deep-link · verify command · expected alert · revert). |
| [`aegis-demo-day.html`](aegis-demo-day.html) | Run it. Slim on-camera run-of-show: pre-flight checklist + the ordered beats with what to click and say. |
| [`aegis-demo-control.html`](aegis-demo-control.html) | Operator copy-panel. Buttons **copy** the exact `demo_mutate.sh` command to your clipboard — you paste and run it in your admin terminal. |

Open any of them directly in a browser (`open docs/demo/aegis-practice-guide.html`). They are
self-contained — no server, no network, no build step.

## How a beat works

1. **Copy** the command from the copy-panel → paste into your **admin terminal**:
   `bash scripts/demo_mutate.sh <control> apply`
2. **Force a run**: `gcloud run jobs execute aegis-collector --region europe-west1 --project aegis-8472`
3. **Show** the change in the Console, the flipped row in BigQuery, and the Google Chat alert.
4. **Revert**: `bash scripts/demo_mutate.sh <control> revert`

Run the baseline collector **twice** before starting (the alert model carries transitions, not
levels — the first run has no prior verdict to compare against).

## Two-identity setup (safe screen-share)

- **Read-only viewer** — the browser you screen-share. A second Chrome profile / incognito
  signed into an account with `roles/viewer` on the boundary folder (`61123933329`). It can see
  everything and change nothing — safe to show.
- **Admin operator** — your terminal (local or Cloud Shell), not necessarily mirrored on screen.
  The only identity with mutate rights; it runs `demo_mutate.sh`.

## Security framing (say this to the CISO)

The kit is entirely read-only — the HTML stages commands to your clipboard, nothing more. The
**only** component that mutates infrastructure is `scripts/demo_mutate.sh`: a single reviewed,
allowlisted, **reversible** script that uses **named test principals only** (never `allUsers`),
guards real/locked buckets, and is run **by a human under separation-of-duties** (the build-time
PreToolUse hook blocks ad-hoc mutations). The collectors themselves are strictly read-only,
verdicts are pure functions, and **UNKNOWN is first-class** — Aegis never synthesizes a PASS for
a resource it cannot read.

## The live auditor dashboard

The read-only **Streamlit auditor dashboard** is built (`aegis-dashboard`, Cloud Run, project
`aegis-8472`, region `europe-west1`). It is the product surface whose tiles flip with each alert —
the third live proof of every beat, alongside the Google Chat alert and the BigQuery `evidence`
row. View it during the demo:

```
gcloud run services proxy aegis-dashboard --region europe-west1 --port 8080
# then open http://localhost:8080
```

The service is private (`--no-allow-unauthenticated`); the proxy uses your authenticated gcloud
session (an Owner/Editor already has `run.invoker`). **Least-privilege story:** even when you open
it as an admin, the dashboard reads evidence only through its own read-only service account
(`aegis-dashboard@`: BigQuery viewer + GCS object viewer) and re-verifies each record's SHA-256 on
sample — it cannot mutate anything. (To give a non-admin auditor access:
`AEGIS_AUDITOR_MEMBER=<principal> bash scripts/bootstrap_run_iam.sh` after deploy.)

See also: [`DEMO_RUNBOOK.md`](../DEMO_RUNBOOK.md) (scripted control table) and
`Aegis_Demo_Mutation_Playbook.md` (the broader illustrative playbook).
