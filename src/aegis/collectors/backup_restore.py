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

# CAI asset types this collector produces evidence for (event-driven scoping).
_SQL = "sqladmin.googleapis.com/Instance"
_DISK = "compute.googleapis.com/Disk"
BACKUP_ASSET_TYPES = {_SQL, _DISK}


def _short_name(asset_name: str | None) -> str:
    """Short resource id from a CAI asset name (…/instances/NAME → NAME)."""
    return asset_name.rsplit("/", 1)[-1] if asset_name else ""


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
        # sqladmin v1beta4 exposes backup runs via backupRuns() (NOT backups(), which
        # has no .list and raised AttributeError → false UNKNOWN on the deployed job).
        items = (
            sql.backupRuns().list(project=project, instance=instance).execute().get("items", [])
        )
    except Exception as exc:  # noqa: BLE001 — API error → UNKNOWN, never silent PASS
        return _err(exc)
    done = [b for b in items if b.get("status") == "SUCCESSFUL" and b.get("endTime")]
    if not done:
        return None
    latest = max(done, key=lambda b: b["endTime"])
    end = datetime.fromisoformat(latest["endTime"].replace("Z", "+00:00"))
    return (datetime.now(timezone.utc) - end).total_seconds() / 3600.0


def _collect_sql(config, run_id, sql, name_filter: str = "",
                 project: str | None = None) -> list[EvidenceRecord]:
    project = project or config.project
    records: list[EvidenceRecord] = []
    try:
        instances = _sql_instances(sql, project)
    except Exception as exc:  # noqa: BLE001 — whole list failed → one UNKNOWN enrollment record
        return [
            _make(config, run_id, "CP-9", ["FedRAMP-High:CP-9"],
                  Resource(project, "global", "sqladmin.Instance", "*"),
                  "sqladmin.instances.list", _err(exc), "enrollment")
        ]

    if name_filter:  # scoped run: only the changed instance
        instances = [i for i in instances if i.get("name") == name_filter]
    for inst in instances:
        try:
            records += _one_sql_instance(config, run_id, sql, inst, project)
        except Exception as exc:  # noqa: BLE001 — one instance failing → UNKNOWN, never drop the run
            name, region = inst.get("name", "?"), inst.get("region", "global")
            records.append(_make(config, run_id, "CP-9", ["FedRAMP-High:CP-9"],
                                 Resource(project, region, "sqladmin.Instance", name),
                                 "sqladmin.instances.get", _err(exc), "enrollment"))
    return records


def _one_sql_instance(config, run_id, sql, inst, project: str | None = None) -> list[EvidenceRecord]:
    project = project or config.project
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


def _resolve_policy_retention(compute, policy_url: str) -> dict:
    """Resolve a snapshot-schedule resource policy → retained-copies + cadence.

    A scheduled snapshot policy IS the disk's backup posture: ``maxRetentionDays``
    is the number of retained stored copies and the schedule frequency is the
    cadence. Raises on API failure so the caller maps it to an UNKNOWN CP-9 record
    (loss of visibility on copy count, never a synthesized PASS).
    """
    parts = policy_url.rstrip("/").split("/")
    name = parts[-1]
    region = parts[parts.index("regions") + 1] if "regions" in parts else ""
    proj = parts[parts.index("projects") + 1] if "projects" in parts else ""
    pol = (
        compute.resourcePolicies()
        .get(project=proj, region=region, resourcePolicy=name)
        .execute()
    )
    ssp = pol.get("snapshotSchedulePolicy", {}) or {}
    retained = (ssp.get("retentionPolicy", {}) or {}).get("maxRetentionDays", 0)
    sched = ssp.get("schedule", {}) or {}
    cadence = (
        "daily" if "dailySchedule" in sched
        else "hourly" if "hourlySchedule" in sched
        else "weekly" if "weeklySchedule" in sched
        else ""
    )
    return {"max_retention_days": retained, "schedule": cadence}


def _snapshot_age_index(compute, project: str):
    """Map disk-name → age-in-hours of its most recent snapshot (float).

    Returns ``(index, None)`` on success or ``(None, err)`` on an API failure so disk
    freshness becomes UNKNOWN rather than a synthesized stale/fresh verdict.
    """
    try:
        snaps = compute.snapshots().list(project=project).execute().get("items", [])
    except Exception as exc:  # noqa: BLE001 — API error → freshness UNKNOWN, never PASS
        return None, _err(exc)
    newest: dict[str, datetime] = {}
    for s in snaps:
        src = s.get("sourceDisk", "")
        ts = s.get("creationTimestamp")
        name = src.rsplit("/", 1)[-1] if src else ""
        if not name or not ts:
            continue
        when = datetime.fromisoformat(ts).astimezone(timezone.utc)
        if name not in newest or when > newest[name]:
            newest[name] = when
    now = datetime.now(timezone.utc)
    return {n: (now - w).total_seconds() / 3600.0 for n, w in newest.items()}, None


def _collect_disks(config, run_id, compute, name_filter: str = "",
                   project: str | None = None) -> list[EvidenceRecord]:
    project = project or config.project
    records: list[EvidenceRecord] = []
    try:
        agg = compute.disks().aggregatedList(project=project).execute().get("items", {})
    except Exception as exc:  # noqa: BLE001
        return [
            _make(config, run_id, "CP-9", ["FedRAMP-High:CP-9"],
                  Resource(project, "global", "compute.Disk", "*"),
                  "compute.disks.aggregatedList", _err(exc), "enrollment")
        ]

    # Resolve the latest-snapshot age per disk once (loss of visibility → UNKNOWN).
    snap_age, snap_err = _snapshot_age_index(compute, project)

    for scope, payload in agg.items():
        for disk in payload.get("disks", []):
            if name_filter and disk.get("name") != name_filter:
                continue  # scoped run: only the changed disk
            try:
                name = disk.get("name", "?")
                zone = (disk.get("zone", "") or scope).rsplit("/", 1)[-1]
                res = Resource(project, zone, "compute.Disk", name)
                policies = disk.get("resourcePolicies") or []
                has_schedule = bool(policies)
                ref = ["FedRAMP-High:CP-9", "SOC2:A1.2"]

                records.append(_make(config, run_id, "CP-9", ref, res,
                                     "compute.disks.aggregatedList",
                                     {"type": "compute.Disk",
                                      "backup_config": "on" if has_schedule else "none"},
                                     "enrollment"))

                # CP-9 posture: resolve the snapshot-schedule policy for retained copies.
                if has_schedule:
                    try:
                        pr = _resolve_policy_retention(compute, policies[0])
                        cp9 = {"retained_copies": pr["max_retention_days"], "online": 1,
                               "schedule": pr["schedule"], "automated": True,
                               "pitr": False, "dest": zone}
                    except Exception as exc:  # noqa: BLE001 — policy unreadable → UNKNOWN
                        cp9 = _err(exc)
                else:
                    cp9 = {"retained_copies": 0, "online": 0, "schedule": "",
                           "automated": False, "pitr": False, "dest": zone}
                records.append(_make(config, run_id, "CP-9", ref, res,
                                     "compute.resourcePolicies.get", cp9, "CP-9"))

                # Freshness: latest-snapshot age vs RPO (only for enrolled/scheduled disks).
                if has_schedule:
                    if snap_err is not None:
                        fresh = snap_err
                    else:
                        age = snap_age.get(name, float("inf"))
                        fresh = {"last_backup_age_h": age, "rpo_h": RPO_HOURS,
                                 "pitr": False, "binlog_current": False}
                    records.append(_make(config, run_id, "CP-9",
                                         ["FedRAMP-High:CP-9", "FedRAMP-High:CP-6(2)"],
                                         res, "compute.snapshots.list", fresh,
                                         "CP-9:freshness"))

                # Encryption (CP-9(8)) — snapshots inherit disk encryption, so the
                # disk key type is the correct evidence surface. Mirrors the SQL
                # CP-9(8) raw shape; emitted for every disk (parity with Cloud SQL).
                cmek = bool((disk.get("diskEncryptionKey") or {}).get("kmsKeyName"))
                enc = {"kms": "customer-managed" if cmek else "google-managed",
                       "fips_validated": True, "required_cmek": False}
                records.append(_make(config, run_id, "CP-9(8)",
                                     ["FedRAMP-High:CP-9(8)", "FedRAMP-High:SC-28"],
                                     res, "compute.disks.aggregatedList", enc, "CP-9(8)"))
            except Exception as exc:  # noqa: BLE001 — one disk failing → UNKNOWN, never drop
                records.append(_make(config, run_id, "CP-9", ["FedRAMP-High:CP-9"],
                                     Resource(project, "global", "compute.Disk",
                                              disk.get("name", "?")),
                                     "compute.disks.aggregatedList", _err(exc), "enrollment"))
    return records


# --- Restore record (CP-9(2)) ------------------------------------------------


def _load_restore_record(src: str) -> dict:
    """Read the pre-run restore record from a ``gs://`` URI or a local path.

    The deployed Cloud Run Job has no local /tmp record, so the default source is
    ``gs://<evidence-bucket>/_restore/latest.json`` (written by the restore harness);
    ``AEGIS_RESTORE_RECORD`` overrides it with either a gs:// URI or a local path. Any
    failure → an error dict so CP-9(2) is UNKNOWN, never a synthesized PASS.
    """
    try:
        if src.startswith("gs://"):
            from google.cloud import storage  # lazy: not needed for unit tests

            bucket, _, blob_name = src[len("gs://"):].partition("/")
            data = storage.Client().bucket(bucket).blob(blob_name).download_as_bytes()
            return json.loads(data)
        with open(src) as fh:
            return json.load(fh)
    except Exception:  # noqa: BLE001 — no pre-run restore record → UNKNOWN, never PASS
        return {"error": "no_restore_record"}


def _restore_record(config, run_id, restore_record: dict | None) -> list[EvidenceRecord]:
    if restore_record is None:
        src = os.environ.get(
            "AEGIS_RESTORE_RECORD", f"gs://{config.evidence_bucket}/_restore/latest.json"
        )
        restore_record = _load_restore_record(src)
    res = Resource(config.project, config.region or "global", "restore_test",
                   restore_record.get("src_instance", "aegis-sql-demo"))
    return [_make(config, run_id, "CP-9(2)", ["FedRAMP-High:CP-9(2)", "SOC2:A1.3"],
                  res, "scripts/restore_harness.sh", restore_record, "CP-9(2)")]


def collect(config: Config, run_id: str, *, clients: dict | None = None,
            restore_record: dict | None = None,
            scope: dict | None = None,
            projects: list[str] | None = None) -> list[EvidenceRecord]:
    """Collect Collector-2 backup/restore evidence across the fleet (read-only).

    Cloud SQL + Compute disk enrollment is evaluated for EVERY project in `projects`
    (default `[config.project]`) — the type-driven backup posture per project. The
    CP-9(2) live-restore record stays a SINGLE host-project record (it reads the GCS
    restore record for the host instance and must not be multiplied per project).

    When `scope` is set (event-driven run), only the matching asset type is
    collected — and nothing for non-backup asset types (e.g. a bucket/sink change,
    which Collector 1 owns) — so a scoped run is narrow and fast. `scope.asset_name`
    narrows further to the single changed Cloud SQL instance / Compute disk.
    """
    scope_type = scope.get("asset_type") if scope else None
    if scope_type is not None and scope_type not in BACKUP_ASSET_TYPES:
        return []  # not a backup asset — Collector 1 owns it
    name_filter = _short_name(scope.get("asset_name")) if scope else ""
    want_sql = scope_type in (None, _SQL)
    want_disk = scope_type in (None, _DISK)
    fleet = projects or [config.project]

    records: list[EvidenceRecord] = []
    try:
        cl = clients or _clients()
    except Exception as exc:  # noqa: BLE001 — client/ADC failure → UNKNOWN, never raise out
        p = config.project
        records.append(_make(config, run_id, "CP-9", ["FedRAMP-High:CP-9"],
                             Resource(p, "global", "sqladmin.Instance", "*"),
                             "sqladmin/compute client init", _err(exc), "enrollment"))
        if want_sql:
            records += _restore_record(config, run_id, restore_record)
        return records
    for proj in fleet:
        if want_sql:
            records += _collect_sql(config, run_id, cl["sql"], name_filter, project=proj)
        if want_disk:
            records += _collect_disks(config, run_id, cl["compute"], name_filter, project=proj)
    if want_sql:
        # CP-9(2) sampled-restore evidence is a SINGLE host-project Cloud SQL restore test.
        records += _restore_record(config, run_id, restore_record)
    return records
