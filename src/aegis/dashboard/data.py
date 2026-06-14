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
from aegis.evidence.store import object_path
from aegis.schema import EvidenceRecord, Resource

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


def sample_candidates(
    config: Config, *, control_id: str | None = None, project: str | None = None,
    run_id: str | None = None, limit: int = 200, bq=None,
) -> list[dict]:
    """Filtered navigation rows for sampling — NO verdict column is surfaced here."""
    client = _bq(config, bq)
    conds, params = [], []
    from google.cloud import bigquery  # lazy: only for ScalarQueryParameter

    for col, val in (("control_id", control_id), ("project", project), ("run_id", run_id)):
        if val:
            conds.append(f"{col} = @{col}")
            params.append(bigquery.ScalarQueryParameter(col, "STRING", val))
    where = ("WHERE " + " AND ".join(conds)) if conds else ""
    sql = f"""
        SELECT run_id, control_id, project, region, resource_id, collected_at, record_hash
        FROM {_evidence_table(config)}
        {where}
        ORDER BY collected_at DESC
        LIMIT {int(limit)}
    """
    job = client.query(sql, job_config=bigquery.QueryJobConfig(query_parameters=params))
    return [dict(r) for r in job]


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
