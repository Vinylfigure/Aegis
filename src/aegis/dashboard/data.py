"""Data-access + pure shaping for the auditor dashboard (imports WITHOUT Streamlit).

Two strictly separated paths:
  * BigQuery — NAVIGATION ONLY (which records exist, latest per key, run index).
    Never the authoritative verdict for an audited sample.
  * GCS WORM — the authoritative object. `fetch_and_verify` downloads it and
    RE-VERIFIES the SHA-256 via `EvidenceRecord.verify_hash` (the exact
    `schema.record_hash` used at write time). This is the audit guarantee.

GCP clients are imported LAZILY and injectable (`client=` / `bq=`) so this module
imports and unit-tests without the google-cloud SDKs, matching the rest of Aegis.
"""

from __future__ import annotations

from datetime import datetime

from aegis.config import Config
from aegis.dashboard import catalog
from aegis.evidence.store import object_path
from aegis.schema import EvidenceRecord, Resource

BQ_CONSOLE = "https://console.cloud.google.com/bigquery"

# Coverage-Matrix responsibility split for the OSI view. Inherited = satisfied by
# the GCP-managed substrate (the entity selects/enables but does not operate it,
# e.g. FIPS-validated at-rest crypto modules); everything else is entity-configured.
# Documented mapping — adjust to the canonical PRD matrix if/when one is published.
INHERITED_FROM_GCP = {"SC-28(1)", "CP-9(8)"}

_ALERTING = {"FAIL", "UNKNOWN", "FINDING"}


# --- pure shaping (no GCP, no Streamlit — unit-testable) ----------------------


def object_key(row: dict) -> str:
    """The WORM object key for a navigation row — reuses `store.object_path` exactly.

    Builds a partial EvidenceRecord from the 5 key components object_path reads
    (control_id, project, region, run_id, record_hash); the other fields are
    placeholders object_path ignores, so the key can never drift from the writer.
    """
    rec = EvidenceRecord(
        run_id=row["run_id"],
        control_id=row["control_id"],
        framework_refs=[],
        resource=Resource(row["project"], row["region"], "", row["resource_id"]),
        collected_at="",
        collector_version="",
        policy_version="",
        source_endpoint="",
        raw_observation={},
        assessment=row.get("assessment", ""),
        reason="",
        record_hash=row["record_hash"],
    )
    return object_path(rec)


def _age_seconds(collected_at: str, now: datetime) -> float | None:
    try:
        ts = datetime.fromisoformat(collected_at.replace("Z", "+00:00"))
        return (now - ts).total_seconds()
    except (ValueError, AttributeError):
        return None


def build_grid(
    rows: list[dict],
    *,
    now: datetime,
    prev_state: dict[str, str] | None = None,
    stale_after_seconds: float = 2 * 3600,
) -> list[dict]:
    """Shape navigation rows into control-health tiles (pure).

    Each tile is {control_id, project, region, assessment, age_seconds, stale,
    transitioned}. `assessment` is the INDEXED value (the UI labels it
    "re-verify on sample"); a UNKNOWN/stale tile is a visibility loss (amber), never
    a silent PASS. `transitioned` flags a tile that just moved into FAIL/UNKNOWN vs
    `prev_state` (same definition the Chat alerts use).
    """
    prev_state = prev_state or {}
    tiles = []
    for r in rows:
        age = _age_seconds(r.get("collected_at", ""), now)
        key = f"{r['control_id']}|{r['resource_id']}"
        prev = prev_state.get(key)
        to = r["assessment"]
        tiles.append(
            {
                "control_id": r["control_id"],
                "project": r["project"],
                "region": r["region"],
                "resource_id": r["resource_id"],
                "assessment": to,
                "age_seconds": age,
                "stale": age is not None and age > stale_after_seconds,
                "transitioned": to != prev and to in {"FAIL", "UNKNOWN"},
            }
        )
    return sorted(tiles, key=lambda t: (t["control_id"], t["project"], t["region"]))


def open_exceptions(rows: list[dict]) -> int:
    """Count of latest non-PASS states (FAIL/UNKNOWN/FINDING) — derived, no store."""
    return sum(1 for r in rows if r.get("assessment") in _ALERTING)


def kpi_summary(rows: list[dict]) -> dict:
    """Executive roll-up over a record set: counts by state + compliance %.

    Compliance % = PASS / (records that carry a meaningful verdict). FINDING
    (unenrolled-but-eligible) counts against compliance; out-of-scope is already
    PASS in the data, so this is an honest ratio.
    """
    by = {"PASS": 0, "FAIL": 0, "UNKNOWN": 0, "FINDING": 0}
    for r in rows:
        by[r.get("assessment", "UNKNOWN")] = by.get(r.get("assessment", "UNKNOWN"), 0) + 1
    total = sum(by.values())
    pct = round(100 * by["PASS"] / total) if total else 0
    return {"counts": by, "total": total, "compliance_pct": pct}


def group_controls_by_domain(control_ids: list[str]) -> dict[str, list[str]]:
    """Group control_ids by their catalog domain (the two evidence collectors)."""
    groups: dict[str, list[str]] = {}
    for cid in sorted(set(control_ids)):
        groups.setdefault(catalog.control_meta(cid).domain or "Other", []).append(cid)
    return groups


def filter_by_framework(control_ids: list[str], framework: str) -> list[str]:
    """Control_ids referenced by a framework family ('FedRAMP-High' | 'SOC 2')."""
    return [c for c in control_ids if framework in catalog.frameworks_for(c)]


def coverage_matrix(rows: list[dict]) -> dict:
    """Projects × regions coverage from a record set (pure).

    Returns {projects, regions, cells:{(project,region):count}} — the visual answer
    to 'did we miss a project/region?'.
    """
    projects = sorted({r["project"] for r in rows})
    regions = sorted({r["region"] for r in rows})
    cells: dict[tuple[str, str], int] = {}
    for r in rows:
        cells[(r["project"], r["region"])] = cells.get((r["project"], r["region"]), 0) + 1
    return {"projects": projects, "regions": regions, "cells": cells}


def partition_osi(rows: list[dict]) -> dict[str, list[dict]]:
    """Per-control inventory split into entity-responsible vs inherited-from-GCP."""
    by_control: dict[str, dict[str, list[dict]]] = {}
    for r in rows:
        cid = r["control_id"]
        bucket = "inherited" if cid in INHERITED_FROM_GCP else "entity"
        by_control.setdefault(cid, {"entity": [], "inherited": []})
        # store under the chosen bucket; the OTHER bucket stays empty for that control
        by_control[cid][bucket].append(r)
    return by_control


# --- BigQuery navigation reads (NAVIGATION ONLY) -----------------------------


def _bq(config: Config, bq=None):
    if bq is not None:
        return bq
    from google.cloud import bigquery  # lazy

    return bigquery.Client(project=config.project)


def _evidence_table(config: Config) -> str:
    return f"`{config.project}.{config.dataset}.evidence`"


def latest_assessments(config: Config, *, bq=None) -> list[dict]:
    """Latest assessment per (control_id, project, region, resource_id) — navigation."""
    client = _bq(config, bq)
    sql = f"""
        SELECT control_id, project, region, resource_id, assessment,
               collected_at, record_hash, run_id FROM (
          SELECT control_id, project, region, resource_id, assessment,
                 collected_at, record_hash, run_id,
                 ROW_NUMBER() OVER (
                   PARTITION BY control_id, project, region, resource_id
                   ORDER BY run_id DESC
                 ) AS rn
          FROM {_evidence_table(config)}
        )
        WHERE rn = 1
    """
    return [dict(r) for r in client.query(sql)]


def latest_records(config: Config, *, bq=None) -> list[dict]:
    """EVERY evidence record at each (control_id, project, region, resource_id)'s
    latest run — NOT collapsed to one per resource.

    Several aspects share a control_id (e.g. CP-9 enrollment / posture / freshness /
    retention on the same resource), so the executive per-resource view needs all of
    them. This returns the full aspect set at each resource's most-recent run.
    """
    client = _bq(config, bq)
    table = _evidence_table(config)
    sql = f"""
        WITH latest AS (
          SELECT control_id, project, region, resource_id, MAX(run_id) AS run_id
          FROM {table}
          GROUP BY control_id, project, region, resource_id
        )
        SELECT e.run_id, e.control_id, e.project, e.region, e.resource_id,
               e.assessment, e.collected_at, e.record_hash
        FROM {table} e
        JOIN latest l
          ON e.control_id = l.control_id AND e.project = l.project
         AND e.region = l.region AND e.resource_id = l.resource_id
         AND e.run_id = l.run_id
    """
    return [dict(r) for r in client.query(sql)]


def compliance_duration(config: Config, *, bq=None) -> dict[str, str]:
    """For each currently non-PASS resource-check, the START (collected_at) of its current
    non-PASS streak — so the UI can show how long it has been out of compliance.

    Keyed 'control_id|project|region|resource_id' → streak_start ISO timestamp. Resources
    whose latest verdict is PASS are absent. One window query over the full history.
    """
    client = _bq(config, bq)
    table = _evidence_table(config)
    sql = f"""
        WITH ranked AS (
          SELECT control_id, project, region, resource_id, run_id, collected_at, assessment,
                 ROW_NUMBER() OVER (
                   PARTITION BY control_id, project, region, resource_id ORDER BY run_id DESC
                 ) AS rn
          FROM {table}
        ),
        latest AS (SELECT * FROM ranked WHERE rn = 1 AND assessment != 'PASS'),
        last_pass AS (
          SELECT control_id, project, region, resource_id, MAX(run_id) AS last_pass_run
          FROM ranked WHERE assessment = 'PASS'
          GROUP BY control_id, project, region, resource_id
        )
        SELECT l.control_id, l.project, l.region, l.resource_id,
               MIN(r.collected_at) AS streak_start
        FROM latest l
        JOIN ranked r USING (control_id, project, region, resource_id)
        LEFT JOIN last_pass p USING (control_id, project, region, resource_id)
        WHERE r.assessment != 'PASS'
          AND (p.last_pass_run IS NULL OR r.run_id > p.last_pass_run)
        GROUP BY l.control_id, l.project, l.region, l.resource_id
    """
    out: dict[str, str] = {}
    for r in client.query(sql):
        out[f"{r['control_id']}|{r['project']}|{r['region']}|{r['resource_id']}"] = r["streak_start"]
    return out


def logs_explorer_link(project: str, log_filter: str) -> str:
    """Cloud Logging 'Logs Explorer' deep-link pre-filtered to a resource's audit entries."""
    import urllib.parse

    return (f"https://console.cloud.google.com/logs/query;"
            f"query={urllib.parse.quote(log_filter)}?project={project}")


def audit_events(config: Config, *, project: str, region: str, resource_id: str,
                 resource_type: str, limit: int = 5, client=None) -> dict:
    """Recent CHANGE events (who/when/method) for a resource from Cloud Audit Admin
    Activity logs. Returns {events:[{principal,method,timestamp}], filter, error}.

    Read-only (the dashboard SA needs roles/logging.viewer). Any failure degrades to an
    error string so the UI shows 'audit trail unavailable' rather than breaking.
    """
    log_filter = catalog.audit_log_filter(project, region, resource_id, resource_type)
    try:
        if client is None:
            from google.cloud import logging_v2  # lazy

            client = logging_v2.Client(project=project)
        entries = client.list_entries(
            filter_=log_filter, order_by="timestamp desc", max_results=limit,
            resource_names=[f"projects/{project}"],
        )
        events = []
        for e in entries:
            rep = e.to_api_repr()
            pp = rep.get("protoPayload", {})
            events.append({
                "principal": pp.get("authenticationInfo", {}).get("principalEmail", "—"),
                "method": pp.get("methodName", rep.get("logName", "")),
                "timestamp": rep.get("timestamp", ""),
            })
        return {"events": events, "filter": log_filter, "error": None}
    except Exception as exc:  # noqa: BLE001 — audit-log read is best-effort enrichment
        return {"events": [], "filter": log_filter, "error": f"{type(exc).__name__}: {exc}"}


def first_seen(config: Config, *, bq=None) -> dict[str, dict]:
    """Earliest run/timestamp each resource-record key was observed — for the
    auto-capture / discovery view (a resource first seen in the latest run is newly
    discovered). Keyed by 'control_id|project|region|resource_id'.
    """
    client = _bq(config, bq)
    sql = f"""
        SELECT control_id, project, region, resource_id,
               MIN(run_id) AS first_run, MIN(collected_at) AS first_seen
        FROM {_evidence_table(config)}
        GROUP BY control_id, project, region, resource_id
    """
    out: dict[str, dict] = {}
    for r in client.query(sql):
        key = f"{r['control_id']}|{r['project']}|{r['region']}|{r['resource_id']}"
        out[key] = {"first_run": r["first_run"], "first_seen": r["first_seen"]}
    return out


def previous_assessments(config: Config, *, bq=None) -> dict[str, str]:
    """Per (control_id, resource_id) the SECOND-latest assessment — for transition
    badges on the grid (same key shape the alerting path uses). Navigation only.
    """
    client = _bq(config, bq)
    sql = f"""
        SELECT control_id, resource_id, assessment FROM (
          SELECT control_id, resource_id, assessment,
                 ROW_NUMBER() OVER (
                   PARTITION BY control_id, resource_id ORDER BY run_id DESC
                 ) AS rn
          FROM {_evidence_table(config)}
        )
        WHERE rn = 2
    """
    return {f"{r['control_id']}|{r['resource_id']}": r["assessment"] for r in client.query(sql)}


def runs_index(config: Config, *, bq=None) -> list[dict]:
    """Distinct runs with their time bounds — for the sampling date/run filter."""
    client = _bq(config, bq)
    sql = f"""
        SELECT run_id, MIN(collected_at) AS started, MAX(collected_at) AS ended,
               COUNT(*) AS records
        FROM {_evidence_table(config)}
        GROUP BY run_id ORDER BY run_id DESC
    """
    return [dict(r) for r in client.query(sql)]


def sample_sql_text(
    config: Config, *, control_id=None, project=None, run_id=None,
    start=None, end=None, limit=50, order="random",
) -> str:
    """The exact SQL the sampling query runs, params inlined — shown to the auditor
    and used to build the BigQuery console deep-link (transparency, re-performability).
    """
    conds = []
    if control_id:
        conds.append(f"control_id = '{control_id}'")
    if project:
        conds.append(f"project = '{project}'")
    if run_id:
        conds.append(f"run_id = '{run_id}'")
    if start:
        conds.append(f"collected_at >= '{start}'")
    if end:
        conds.append(f"collected_at <= '{end}'")
    where = ("WHERE " + " AND ".join(conds)) if conds else ""
    order_by = "RAND()" if order == "random" else "collected_at DESC"
    return (
        "SELECT run_id, control_id, project, region, resource_id, collected_at, record_hash\n"
        f"FROM {_evidence_table(config)}\n"
        f"{where}\nORDER BY {order_by}\nLIMIT {int(limit)}"
    )


def sample_candidates(
    config: Config, *, control_id: str | None = None, project: str | None = None,
    run_id: str | None = None, start: str | None = None, end: str | None = None,
    limit: int = 50, order: str = "random", bq=None,
) -> list[dict]:
    """Filtered navigation rows for sampling — NO verdict column is surfaced here.

    Supports a collected_at date range and an N-row sample (random by default — the
    statistically defensible auditor pick), or most-recent when order='recent'.
    """
    from google.cloud import bigquery  # lazy: only for ScalarQueryParameter

    client = _bq(config, bq)
    conds, params = [], []
    for col, val in (("control_id", control_id), ("project", project), ("run_id", run_id)):
        if val:
            conds.append(f"{col} = @{col}")
            params.append(bigquery.ScalarQueryParameter(col, "STRING", val))
    if start:
        conds.append("collected_at >= @start")
        params.append(bigquery.ScalarQueryParameter("start", "STRING", start))
    if end:
        conds.append("collected_at <= @end")
        params.append(bigquery.ScalarQueryParameter("end", "STRING", end))
    where = ("WHERE " + " AND ".join(conds)) if conds else ""
    order_by = "RAND()" if order == "random" else "collected_at DESC"
    sql = f"""
        SELECT run_id, control_id, project, region, resource_id, collected_at, record_hash
        FROM {_evidence_table(config)}
        {where}
        ORDER BY {order_by}
        LIMIT {int(limit)}
    """
    job = client.query(sql, job_config=bigquery.QueryJobConfig(query_parameters=params))
    return [dict(r) for r in job]


def bq_console_link(project: str, sql: str) -> str:
    """A BigQuery console deep-link that opens the given SQL pre-filled."""
    import urllib.parse

    return f"{BQ_CONSOLE}?project={project}&ws=!1m0&sql={urllib.parse.quote(sql)}"


# --- GCS WORM verification (AUTHORITATIVE; never cached) ----------------------


def _storage(config: Config, client=None):
    if client is not None:
        return client
    from google.cloud import storage  # lazy

    return storage.Client(project=config.project)


def fetch_and_verify(config: Config, key: str, *, client=None) -> dict:
    """Download a WORM object and RE-VERIFY its SHA-256 live (the audit guarantee).

    Returns {hash_ok, stored_hash, recomputed_hash, record, generation, error}.
    The displayed verdict (`record.assessment`) is trustworthy ONLY when hash_ok.
    Any read/parse error → a result with `error` set (loss of visibility), never a
    silent success.
    """
    import json

    storage_client = _storage(config, client)
    try:
        blob = storage_client.bucket(config.evidence_bucket).blob(key)
        text = blob.download_as_text()
        parsed = json.loads(text)
        rec = EvidenceRecord(
            **{**parsed, "resource": Resource(**parsed["resource"])}
        )
        recomputed = EvidenceRecord(
            run_id=rec.run_id, control_id=rec.control_id, framework_refs=rec.framework_refs,
            resource=rec.resource, collected_at=rec.collected_at,
            collector_version=rec.collector_version, policy_version=rec.policy_version,
            source_endpoint=rec.source_endpoint, raw_observation=rec.raw_observation,
            assessment=rec.assessment, reason=rec.reason,
        ).stamped().record_hash
        return {
            "hash_ok": rec.verify_hash(),
            "stored_hash": rec.record_hash,
            "recomputed_hash": recomputed,
            "record": rec,
            "generation": getattr(blob, "generation", None),
            "error": None,
        }
    except Exception as exc:  # noqa: BLE001 — read/parse failure is loss of visibility
        return {"hash_ok": False, "stored_hash": None, "recomputed_hash": None,
                "record": None, "generation": None, "error": f"{type(exc).__name__}: {exc}"}


def fetch_records_for(config: Config, rows: list[dict], *, client=None) -> list[dict]:
    """Batch fetch+verify the WORM objects for a set of navigation rows.

    Returns one dict per row: {row, verify} where `verify` is the `fetch_and_verify`
    result (record, hash_ok, …). Used when a control card expands to show each
    resource's CURRENT configuration + live hash re-verification together.
    """
    storage_client = _storage(config, client)
    return [
        {"row": r, "verify": fetch_and_verify(config, object_key(r), client=storage_client)}
        for r in rows
    ]


def bucket_lock_state(config: Config, *, client=None) -> dict:
    """Read the evidence bucket's WORM posture (retention/lock/versioning)."""
    storage_client = _storage(config, client)
    try:
        b = storage_client.get_bucket(config.evidence_bucket)
        return {
            "retention_seconds": b.retention_period or 0,
            "retention_locked": bool(b.retention_policy_locked),
            "versioning": bool(b.versioning_enabled),
            "error": None,
        }
    except Exception as exc:  # noqa: BLE001
        return {"retention_seconds": 0, "retention_locked": False,
                "versioning": False, "error": f"{type(exc).__name__}: {exc}"}


def load_run_object(config: Config, run_id: str, name: str, *, client=None) -> dict | None:
    """Fetch an authoritative per-run WORM object (reconciliation / run_digest)."""
    import json

    storage_client = _storage(config, client)
    try:
        blob = storage_client.bucket(config.evidence_bucket).blob(f"_runs/{run_id}/{name}.json")
        return json.loads(blob.download_as_text())
    except Exception:  # noqa: BLE001 — absent/denied run object → None (caller shows amber)
        return None
