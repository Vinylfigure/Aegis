"""Aegis run orchestrator — one pass of the pipeline (PRD §2).

discovery → Collector 1 → (pure verdicts) → WORM write → reconcile → BQ index →
alert transitions. This module is the Cloud Run Job entrypoint (`python -m aegis.run`).
Deterministic verdicts; all GCP I/O lives here and in the collector/store, never in
the verdict path. GCP clients are imported lazily.
"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import asdict
from datetime import datetime, timezone

from aegis.alerting import alert_transitions, compute_transitions
from aegis.collectors import audit_logging, backup_restore
from aegis.config import Config, load_config
from aegis.discovery import (
    data_access_eligible_projects,
    discover,
    project_ids,
    project_regions,
)
from aegis.evidence.reconcile import (
    build_run_digest,
    population_findings,
    reconcile,
    run_state,
)
from aegis.evidence.store import index_record, write_record
from aegis.oscal import build_assessment_results
from aegis.schema import EvidenceRecord, canonical_json


def new_run_id() -> str:
    """Timestamped, collision-resistant run id, e.g. 2026-06-13T03:00:00Z-7f3a."""
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"{ts}-{uuid.uuid4().hex[:4]}"


def _transition_key(control_id: str, resource_type: str, resource_id: str) -> str:
    # Keyed by (control, resource_type, resource_id): some controls emit MULTIPLE
    # records for the same resource_id under the same control_id but a different
    # resource.type (e.g. AU-2 audit-config vs AU-2 data_access on a project). Without
    # resource_type those collide and one transition masks the other.
    return f"{control_id}|{resource_type}|{resource_id}"


def _load_prev_state(config: Config, run_id: str) -> dict[str, str]:
    """Last-known prior assessment PER (control,resource) from the BQ index.

    Uses the latest assessment for each key across ALL prior runs (not just the
    single most-recent run). This is required for event-driven SCOPED runs: when
    runs interleave covering different resources, the immediately-prior run may not
    contain this resource at all — comparing against the per-key latest avoids both
    false ABSENT→FAIL alert storms and missed transitions.

    Returns {} on any failure (e.g. first run / empty table) so a cold start
    produces no transitions rather than a false storm.
    """
    try:
        from google.cloud import bigquery

        client = bigquery.Client(project=config.project)
        # COALESCE(resource_type,'') so rows written before the resource_type column
        # existed still match their current-run key (which also uses '' when type is
        # empty) — avoids a one-time false transition storm on the migration boundary.
        sql = f"""
            SELECT control_id, resource_type, resource_id, assessment FROM (
              SELECT control_id, COALESCE(resource_type, '') AS resource_type,
                     resource_id, assessment,
                     ROW_NUMBER() OVER (
                       PARTITION BY control_id, COALESCE(resource_type, ''), resource_id
                       ORDER BY run_id DESC
                     ) AS rn
              FROM `{config.project}.{config.dataset}.evidence`
              WHERE run_id < @run_id
            )
            WHERE rn = 1
        """
        job = client.query(
            sql,
            job_config=bigquery.QueryJobConfig(
                query_parameters=[bigquery.ScalarQueryParameter("run_id", "STRING", run_id)]
            ),
        )
        return {
            _transition_key(r["control_id"], r["resource_type"], r["resource_id"]): r["assessment"]
            for r in job
        }
    except Exception:  # noqa: BLE001 — no prior state is a valid cold start
        return {}


def _lookup_actor(project: str, resource_id: str) -> dict | None:
    """Best-effort: WHO last mutated this resource, from Cloud Audit Logs (admin-activity).

    Returns {principalEmail, methodName, timestamp} for the most recent matching entry, or
    None on ANY failure (no logging access, no match, SDK absent) — the alert still fires
    with control/resource/reason + the Logs Explorer link. Bounded: one read per transition
    (transitions are few). Never raises (loss of the actor lookup must not fail the run).
    """
    if not resource_id:
        return None
    try:
        from google.cloud import logging_v2

        client = logging_v2.Client(project=project)
        needle = resource_id.replace("gs://", "")
        flt = (
            f'logName="projects/{project}/logs/cloudaudit.googleapis.com%2Factivity" '
            f'AND protoPayload.resourceName:"{needle}"'
        )
        for entry in client.list_entries(
            filter_=flt, order_by=logging_v2.DESCENDING, page_size=1
        ):
            payload = entry.payload if isinstance(entry.payload, dict) else {}
            auth = payload.get("authenticationInfo") or {}
            ts = entry.timestamp.isoformat() if entry.timestamp else None
            return {
                "principalEmail": auth.get("principalEmail"),
                "methodName": payload.get("methodName"),
                "timestamp": ts,
            }
        return None
    except Exception:  # noqa: BLE001 — best-effort enrichment; never fail the run/alert
        return None


def _write_run_object(bucket: str, run_id: str, name: str, payload: dict) -> str:
    """Write-once a per-run JSON object (reconciliation / run-digest) to WORM."""
    from google.cloud import storage

    client = storage.Client()
    path = f"_runs/{run_id}/{name}.json"
    blob = client.bucket(bucket).blob(path)
    blob.upload_from_string(
        canonical_json(payload), content_type="application/json", if_generation_match=0
    )
    return f"gs://{bucket}/{path}"


def _oscal_canonical_record(records: list[EvidenceRecord]) -> EvidenceRecord | None:
    """Pick ONE stable record to project into the OSCAL stretch artifact.

    Deterministic so the export is recomputable: prefer the host AU-3 audit-content
    record, otherwise the lexicographically smallest record_hash. Returns None when
    there is nothing to project.
    """
    if not records:
        return None
    au3 = sorted((r for r in records if r.control_id == "AU-3"), key=lambda r: r.record_hash)
    if au3:
        return au3[0]
    return min(records, key=lambda r: r.record_hash)


def run(config: Config | None = None) -> dict:
    """Execute one collection run; return a summary dict."""
    config = config or load_config()
    run_id = new_run_id()
    scope = config.scope()
    if scope:
        print(f"[aegis] run {run_id} — SCOPED event run: {scope} (project={config.project})")
    else:
        print(f"[aegis] run {run_id} — project={config.project} org={config.org_id}")

    # 1. Discovery + completeness (two-source). Discovery scopes to the FLEET boundary
    #    (a folder subtree or the whole org). A scoped run narrows BOTH sources to the
    #    changed asset so reconciliation compares like-for-like over the subset.
    boundary_scope = config.boundary_scope()
    try:
        if scope:
            resources, second_count = discover(
                boundary_scope,
                asset_types=[scope["asset_type"]],
                asset_name=scope.get("asset_name") or None,
            )
        else:
            resources, second_count = discover(boundary_scope)
        cai_count = len(resources)
        boundary = sorted({r.asset_type for r in resources})
    except Exception as exc:  # noqa: BLE001 — discovery failure → 0/UNKNOWN-ish, surfaced
        print(f"[aegis] discovery error: {exc}")
        resources, cai_count, second_count, boundary = [], 0, 0, []

    # The project FLEET: explicit config override, else derived from discovery. The host
    # project is always included so its org-level singletons + per-project controls run.
    projects = config.projects or project_ids(resources)
    if config.project and config.project not in projects:
        projects = sorted({*projects, config.project})
    print(f"[aegis] fleet projects={projects}")

    # Data Access logging scope (Assumption 3): projects holding a regulated-labelled
    # data store. Label-driven — an unlabelled store is honestly out of scope.
    da_eligible = data_access_eligible_projects(resources)

    # 2. Collectors (1: audit logging & retention; 2: backup & restore). Per-project
    #    controls run for every fleet project; org-level singletons once. Scope, when
    #    set, makes each collector emit only the records for the changed asset type.
    records = audit_logging.collect(
        config, run_id, scope=scope, projects=projects, data_access_eligible=da_eligible
    )
    records += backup_restore.collect(config, run_id, scope=scope, projects=projects)

    # 3. Write WORM + index BQ
    written, hashes = 0, []
    curr_state: dict[str, str] = {}
    records_by_key: dict[str, dict] = {}  # per-key context for the enriched Chat alert
    for rec in records:
        try:
            uri = write_record(config.evidence_bucket, rec)
            index_record(config.dataset, rec)
            written += 1
            hashes.append(rec.record_hash)
            key = _transition_key(rec.control_id, rec.resource.type, rec.resource.id)
            curr_state[key] = rec.assessment
            records_by_key[key] = {
                "control_id": rec.control_id,
                "project": rec.resource.project,
                "region": rec.resource.region,
                "resource_type": rec.resource.type,
                "resource_id": rec.resource.id,
                "reason": rec.reason,
                "collected_at": rec.collected_at,
            }
            print(f"  {rec.assessment:8} {rec.control_id:9} {rec.resource.id} -> {uri}")
        except Exception as exc:  # noqa: BLE001 — a write failure must not drop the run
            print(f"  WRITE-ERROR {rec.control_id} {rec.resource.id}: {exc}")

    # 4. Reconcile + run state + run digest
    unknown_count = sum(1 for r in records if r.assessment == "UNKNOWN")
    unaccounted = abs(cai_count - second_count)

    # Completeness, keyed by project AND by (project × region) — the requirements name
    # regions explicitly. A fleet project, or a boundary (project, region) holding
    # in-scope resources, that produced NO record is a population gap → run FAIL (it
    # is named, never silently dropped). Asserted only on a full sweep: a scoped event
    # run covers a single changed asset and is never org-wide completeness. Findings
    # ride in the frozen ReconciliationRecord's free-form list (no schema change).
    covered_projects = {r.resource.project for r in records}
    covered_pr = {
        (r.resource.project, r.resource.region)
        for r in records
        if r.resource.region and r.resource.region != "global"
    }
    findings, population_gaps = population_findings(
        projects, covered_projects, project_regions(resources), covered_pr,
        scoped=bool(scope),
    )
    if population_gaps:
        print(f"[aegis] WARNING: completeness gaps: {findings}")

    recon = reconcile(run_id, cai_count, second_count, boundary, findings)
    state = run_state(unaccounted, unknown_count, population_gaps)
    if scope:
        # A scoped event run reconciles ONLY the changed subset — it must never be
        # read as org-wide completeness. The hourly full sweep remains that proof.
        state = f"scoped:{state}"
    prev_digest = ""  # chained from BQ in a later pass; Bucket Lock is the primary anti-tamper
    digest = build_run_digest(run_id, hashes, prev_digest)

    # 5. Persist run-level records to WORM
    try:
        _write_run_object(config.evidence_bucket, run_id, "reconciliation", asdict(recon))
        _write_run_object(config.evidence_bucket, run_id, "run_digest", asdict(digest))
    except Exception as exc:  # noqa: BLE001
        print(f"[aegis] run-object write error: {exc}")

    # 5b. OSCAL stretch artifact — one schema-valid Assessment-Results doc projected
    #     from a single immutable record (derived, not authoritative; never fails the run).
    canonical = _oscal_canonical_record(records)
    if canonical is not None:
        try:
            _write_run_object(
                config.evidence_bucket, run_id, "oscal_assessment_results",
                build_assessment_results(canonical),
            )
        except Exception as exc:  # noqa: BLE001 — OSCAL export must not fail the run
            print(f"[aegis] oscal export error: {exc}")

    # 6. Alert on transitions (vs prior run). Enrich each alerting transition with a
    #    best-effort "who/when" from the audit log so the Chat card is glanceable.
    prev_state = _load_prev_state(config, run_id)
    transitions = compute_transitions(prev_state, curr_state)
    actors = {
        t["key"]: _lookup_actor(
            records_by_key.get(t["key"], {}).get("project", config.project),
            records_by_key.get(t["key"], {}).get("resource_id", ""),
        )
        for t in transitions
    }
    try:
        alert_transitions(
            f"projects/{config.project}/topics/{config.topic}",
            run_id,
            transitions,
            chat_webhook=os.environ.get("AEGIS_CHAT_WEBHOOK"),
            records=records_by_key,
            actors=actors,
            ctx={"project": config.project, "dataset": config.dataset},
        )
    except Exception as exc:  # noqa: BLE001 — alerting must not fail the run
        print(f"[aegis] alert error: {exc}")

    summary = {
        "run_id": run_id,
        "records": len(records),
        "written": written,
        "state": state,
        "scope": scope,  # None for a full sweep; the changed asset for an event run
        "projects": len(projects),
        "projects_covered": len(covered_projects & set(projects)),
        "regions_covered": len(covered_pr),
        "pass": sum(1 for r in records if r.assessment == "PASS"),
        "fail": sum(1 for r in records if r.assessment == "FAIL"),
        "unknown": unknown_count,
        "cai_count": cai_count,
        "list_api_count": second_count,
        "delta": recon.delta,
        "transitions": len(transitions),
        "run_digest": digest.run_digest,
    }
    print(f"[aegis] {json.dumps(summary, sort_keys=True)}")
    return summary


def main() -> None:
    run()


if __name__ == "__main__":
    main()
