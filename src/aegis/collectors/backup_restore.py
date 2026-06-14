"""Collector 2 — Backup & Restore Validation (PRD §5, Coverage-Matrix §2).

Enrollment is TYPE-DRIVEN: every in-scope Cloud SQL instance and Compute disk within the
boundary is required to have a compliant backup (no label needed). READ-ONLY and idempotent;
any read failure → UNKNOWN record (never dropped). Verdicts are the PURE functions in
`aegis.verdict`; this module only gathers `raw_observation` and stamps records. GCP clients
are imported LAZILY so the module imports without the SDKs.

Restore evidence (CP-9(2)) is a PRE-RUN record produced by `scripts/restore_harness.sh`
(restore → integrity invariant → teardown); this collector INGESTS that JSON record.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone

from aegis.config import Config
from aegis.schema import EvidenceRecord, Resource
from aegis.verdict import verdict_for

COLLECTOR_VERSION = "0.1.0"
REQUIRED_RETAINED_BACKUPS = 3  # CP-9 "≥3 copies" floor (exercise canonical)
RPO_HOURS = 24  # CP-9 daily policy RPO


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _err(exc: Exception) -> dict:
    return {"error": type(exc).__name__, "detail": str(exc)[:200]}


def _make(config, run_id, control_id, framework_refs, resource, endpoint, raw, key):
    assessment, reason = verdict_for(key, raw)
    return EvidenceRecord(
        run_id=run_id,
        control_id=control_id,
        framework_refs=framework_refs,
        resource=resource,
        collected_at=_now(),
        collector_version=COLLECTOR_VERSION,
        policy_version=config.policy_version,
        source_endpoint=endpoint,
        raw_observation=raw,
        assessment=assessment,
        reason=reason,
    ).stamped()


def _clients() -> dict:
    """Read-only Cloud SQL Admin + Compute discovery clients (lazy; auth via ADC/SA)."""
    from googleapiclient import discovery

    return {
        "sql": discovery.build("sqladmin", "v1beta4", cache_discovery=False),
        "compute": discovery.build("compute", "v1", cache_discovery=False),
    }


# --- Cloud SQL ---------------------------------------------------------------


def _sql_instances(sql, project: str) -> list[dict]:
    return sql.instances().list(project=project).execute().get("items", [])


def _latest_backup_age_h(sql, project: str, instance: str):
    """Age-in-hours (float), None if no successful backup, or {'error':...} on API failure.

    An API failure is distinct from 'no backup': the former must become UNKNOWN (loss of
    visibility), never a synthesized PASS — so it returns an error dict the caller propagates.
    """
    try:
        items = sql.backups().list(project=project, instance=instance).execute().get("items", [])
    except Exception as exc:  # noqa: BLE001 — API error → UNKNOWN, never silent PASS
        return _err(exc)
    done = [b for b in items if b.get("status") == "SUCCESSFUL" and b.get("endTime")]
    if not done:
        return None
    latest = max(done, key=lambda b: b["endTime"])
    end = datetime.fromisoformat(latest["endTime"].replace("Z", "+00:00"))
    return (datetime.now(timezone.utc) - end).total_seconds() / 3600.0


def _collect_sql(config, run_id, sql) -> list[EvidenceRecord]:
    project = config.project
    records: list[EvidenceRecord] = []
    try:
        instances = _sql_instances(sql, project)
    except Exception as exc:  # noqa: BLE001 — whole list failed → one UNKNOWN enrollment record
        return [
            _make(config, run_id, "CP-9", ["FedRAMP-High:CP-9"],
                  Resource(project, "global", "sqladmin.Instance", "*"),
                  "sqladmin.instances.list", _err(exc), "enrollment")
        ]

    for inst in instances:
        try:
            records += _one_sql_instance(config, run_id, sql, inst)
        except Exception as exc:  # noqa: BLE001 — one instance failing → UNKNOWN, never drop the run
            name, region = inst.get("name", "?"), inst.get("region", "global")
            records.append(_make(config, run_id, "CP-9", ["FedRAMP-High:CP-9"],
                                 Resource(project, region, "sqladmin.Instance", name),
                                 "sqladmin.instances.get", _err(exc), "enrollment"))
    return records


def _one_sql_instance(config, run_id, sql, inst) -> list[EvidenceRecord]:
    project = config.project
    records: list[EvidenceRecord] = []
    name = inst.get("name", "?")
    region = inst.get("region", "global")
    res = Resource(project, region, "sqladmin.Instance", name)
    bc = inst.get("settings", {}).get("backupConfiguration", {})
    ref = ["FedRAMP-High:CP-9", "SOC2:A1.2"]

    # enrollment (type-driven: must have backups)
    enroll = {"type": "sqladmin.Instance", "backup_config": "on" if bc.get("enabled") else "none"}
    records.append(_make(config, run_id, "CP-9", ref, res,
                         "sqladmin.instances.get", enroll, "enrollment"))

    # CP-9 copy posture
    retained = (bc.get("backupRetentionSettings", {}) or {}).get("retainedBackups", 0)
    pitr = bool(bc.get("pointInTimeRecoveryEnabled") or bc.get("binaryLogEnabled"))
    cp9 = {
        "retained_copies": retained, "online": 1 if bc.get("enabled") else 0,
        "schedule": "daily" if bc.get("enabled") else "",
        "automated": bool(bc.get("enabled")), "pitr": pitr,
        "dest": bc.get("location") or region,
    }
    records.append(_make(config, run_id, "CP-9", ref, res,
                         "sqladmin.instances.get", cp9, "CP-9"))

    # freshness (PITR-aware). An API error → UNKNOWN; 'no backup' is distinct.
    age = _latest_backup_age_h(sql, project, name)
    if isinstance(age, dict):  # backups.list API failure → loss of visibility → UNKNOWN
        fresh: dict = age
    elif age is None and not pitr:
        fresh = {"error": "no_successful_backup_found"}
    else:
        fresh = {"last_backup_age_h": age if age is not None else float("inf"),
                 "rpo_h": RPO_HOURS, "pitr": pitr, "binlog_current": pitr}
    records.append(_make(config, run_id, "CP-9", ["FedRAMP-High:CP-9", "FedRAMP-High:CP-6(2)"],
                         res, "sqladmin.backups.list", fresh, "CP-9:freshness"))

    # retention count
    ret = {"retained_backups": retained, "required_backups": REQUIRED_RETAINED_BACKUPS}
    records.append(_make(config, run_id, "CP-9", ["FedRAMP-High:CP-9", "FedRAMP-High:SI-12"],
                         res, "sqladmin.instances.get", ret, "backup_retention"))

    # encryption (CP-9(8))
    cmek = bool(inst.get("diskEncryptionConfiguration", {}).get("kmsKeyName"))
    enc = {"kms": "customer-managed" if cmek else "google-managed",
           "fips_validated": True, "required_cmek": False}
    records.append(_make(config, run_id, "CP-9(8)", ["FedRAMP-High:CP-9(8)", "FedRAMP-High:SC-28"],
                         res, "sqladmin.instances.get", enc, "CP-9(8)"))

    # offsite / region-separated
    offsite = {"backup_region": bc.get("location") or "", "primary_region": region}
    records.append(_make(config, run_id, "CP-6", ["FedRAMP-High:CP-6", "FedRAMP-High:CP-9(5)"],
                         res, "sqladmin.instances.get", offsite, "offsite_region"))
    return records


# --- Compute disks -----------------------------------------------------------


def _collect_disks(config, run_id, compute) -> list[EvidenceRecord]:
    project = config.project
    records: list[EvidenceRecord] = []
    try:
        agg = compute.disks().aggregatedList(project=project).execute().get("items", {})
    except Exception as exc:  # noqa: BLE001
        return [
            _make(config, run_id, "CP-9", ["FedRAMP-High:CP-9"],
                  Resource(project, "global", "compute.Disk", "*"),
                  "compute.disks.aggregatedList", _err(exc), "enrollment")
        ]

    for scope, payload in agg.items():
        for disk in payload.get("disks", []):
            try:
                name = disk.get("name", "?")
                zone = (disk.get("zone", "") or scope).rsplit("/", 1)[-1]
                res = Resource(project, zone, "compute.Disk", name)
                has_schedule = bool(disk.get("resourcePolicies"))
                ref = ["FedRAMP-High:CP-9", "SOC2:A1.2"]

                records.append(_make(config, run_id, "CP-9", ref, res,
                                     "compute.disks.aggregatedList",
                                     {"type": "compute.Disk",
                                      "backup_config": "on" if has_schedule else "none"},
                                     "enrollment"))
                cp9 = {"retained_copies": 1 if has_schedule else 0, "online": 0,
                       "schedule": "daily" if has_schedule else "",
                       "automated": has_schedule, "pitr": False, "dest": zone}
                records.append(_make(config, run_id, "CP-9", ref, res,
                                     "compute.disks.aggregatedList", cp9, "CP-9"))
            except Exception as exc:  # noqa: BLE001 — one disk failing → UNKNOWN, never drop
                records.append(_make(config, run_id, "CP-9", ["FedRAMP-High:CP-9"],
                                     Resource(project, "global", "compute.Disk",
                                              disk.get("name", "?")),
                                     "compute.disks.aggregatedList", _err(exc), "enrollment"))
    return records


# --- Restore record (CP-9(2)) ------------------------------------------------


def _restore_record(config, run_id, restore_record: dict | None) -> list[EvidenceRecord]:
    if restore_record is None:
        path = os.environ.get("AEGIS_RESTORE_RECORD", "/tmp/aegis_restore_record.json")
        try:
            with open(path) as fh:
                restore_record = json.load(fh)
        except Exception:  # noqa: BLE001 — no pre-run restore record → UNKNOWN, never PASS
            restore_record = {"error": "no_restore_record"}
    res = Resource(config.project, config.region or "global", "restore_test",
                   restore_record.get("src_instance", "aegis-sql-demo"))
    return [_make(config, run_id, "CP-9(2)", ["FedRAMP-High:CP-9(2)", "SOC2:A1.3"],
                  res, "scripts/restore_harness.sh", restore_record, "CP-9(2)")]


def collect(config: Config, run_id: str, *, clients: dict | None = None,
            restore_record: dict | None = None) -> list[EvidenceRecord]:
    """Collect Collector-2 backup/restore evidence (read-only)."""
    records: list[EvidenceRecord] = []
    try:
        cl = clients or _clients()
    except Exception as exc:  # noqa: BLE001 — client/ADC failure → UNKNOWN, never raise out
        p = config.project
        records.append(_make(config, run_id, "CP-9", ["FedRAMP-High:CP-9"],
                             Resource(p, "global", "sqladmin.Instance", "*"),
                             "sqladmin/compute client init", _err(exc), "enrollment"))
        records += _restore_record(config, run_id, restore_record)
        return records
    records += _collect_sql(config, run_id, cl["sql"])
    records += _collect_disks(config, run_id, cl["compute"])
    records += _restore_record(config, run_id, restore_record)
    return records
