"""Collector 1 — Audit Logging & Retention Integrity (PRD §4, Coverage-Matrix §1).

READ-ONLY and idempotent. Each GCP read is wrapped so that any permission/API
error becomes a record with assessment UNKNOWN (never dropped — `gcp-collection.mdc`).
Verdicts are delegated to the PURE functions in `aegis.verdict`; this module only
gathers `raw_observation` and stamps records. GCP clients are imported LAZILY so
the module imports without the SDKs (CI/unit tests run on pytest only).
"""

from __future__ import annotations

from datetime import datetime, timezone

from aegis.config import Config
from aegis.schema import EvidenceRecord, Resource
from aegis.verdict import verdict_for

COLLECTOR_VERSION = "0.1.0"

# Principals allowed broad read on the log/evidence buckets (AU-9(4)). Project
# basic roles are expected; anything else is a broad grant. Org-managed in prod.
_DEFAULT_PRIVILEGED = {
    "projectOwner",
    "projectEditor",
    "projectViewer",
}

# High-risk-change detective rules expected to exist (SI-4/CA-7), by metric id.
_REQUIRED_DETECTIVE_RULES = [
    "aegis_auditconfig_changes",
    "aegis_evidence_bucket_iam_changes",
    "aegis_sink_deletions",
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _make(
    config: Config,
    run_id: str,
    control_id: str,
    framework_refs: list[str],
    resource: Resource,
    endpoint: str,
    raw: dict,
    verdict_key: str,
) -> EvidenceRecord:
    """Map one observation through its PURE verdict into a stamped record."""
    assessment, reason = verdict_for(verdict_key, raw)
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


# --- lazy client factory -----------------------------------------------------


def _clients() -> dict:
    """Build read-only GCP clients (lazy import; auth via attached SA / ADC)."""
    from google.cloud import monitoring_v3, storage
    from google.cloud.logging_v2.services.config_service_v2 import ConfigServiceV2Client
    from google.cloud.logging_v2.services.metrics_service_v2 import MetricsServiceV2Client
    from googleapiclient import discovery

    return {
        "storage": storage.Client(),
        "logging_config": ConfigServiceV2Client(),
        "logging_metrics": MetricsServiceV2Client(),
        "monitoring": monitoring_v3.AlertPolicyServiceClient(),
        "crm": discovery.build("cloudresourcemanager", "v1", cache_discovery=False),
    }


def _err(exc: Exception) -> dict:
    return {"error": type(exc).__name__, "detail": str(exc)[:200]}


# --- individual reads (each returns a raw_observation dict) -------------------


def _read_audit_configs(crm, project: str) -> dict:
    """projects.getIamPolicy → auditConfigs (AU-2 + data_access source)."""
    try:
        policy = (
            crm.projects()
            .getIamPolicy(resource=project, body={"options": {"requestedPolicyVersion": 3}})
            .execute()
        )
        audit_configs = policy.get("auditConfigs", [])
        exempted = sorted(
            {
                m
                for ac in audit_configs
                for cfg in ac.get("auditLogConfigs", [])
                for m in cfg.get("exemptedMembers", [])
            }
        )
        log_types = sorted(
            {
                cfg.get("logType")
                for ac in audit_configs
                if ac.get("service") in ("allServices", "")
                for cfg in ac.get("auditLogConfigs", [])
            }
        )
        return {
            "auditConfigs_present": bool(audit_configs),
            "exemptedMembers": exempted,
            "_log_types": log_types,
        }
    except Exception as exc:  # noqa: BLE001 — any failure → UNKNOWN, never drop
        return _err(exc)


def _read_bucket(storage_client, bucket_name: str) -> dict:
    """storage.buckets.get → retention/lock/versioning/CMEK + IAM (AU-11/SC-28/AU-9(4))."""
    try:
        b = storage_client.get_bucket(bucket_name)
        members: set[str] | None = set()
        iam_error: str | None = None
        try:
            policy = b.get_iam_policy(requested_policy_version=3)
            for binding in policy.bindings:
                members.update(binding.get("members", []))
        except Exception as exc:  # noqa: BLE001 — IAM read denied → AU-9(4) UNKNOWN, never PASS
            members, iam_error = None, type(exc).__name__
        return {
            "retention_seconds": b.retention_period or 0,
            "retention_locked": bool(b.retention_policy_locked),
            "versioning": bool(b.versioning_enabled),
            "kms": "customer-managed" if b.default_kms_key_name else "google-managed",
            "fips_validated": True,  # GCS at-rest encryption is FIPS-validated by Google
            "required_cmek": False,  # org param: CMEK not required for the demo
            "members": sorted(members) if members is not None else None,
            "iam_error": iam_error,
            "privileged_set": sorted(_DEFAULT_PRIVILEGED),
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _read_org_sink(logging_config, org_id: str, sink_name: str) -> dict:
    """logging sinks.get → include_children + exclusions (AU-6 export completeness)."""
    try:
        name = f"organizations/{org_id}/sinks/{sink_name}"
        sink = logging_config.get_sink(sink_name=name)
        exclusions = [e.name for e in sink.exclusions]
        return {
            "include_children": bool(sink.include_children),
            "exclusions": exclusions,
            "destination": sink.destination,
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _read_alert_policies(monitoring, project: str) -> dict:
    """monitoring alert policies (AU-5(2) failure alert exists)."""
    try:
        policies = list(monitoring.list_alert_policies(name=f"projects/{project}"))
        names = [p.display_name for p in policies]
        present = any("logging" in n.lower() or "failure" in n.lower() for n in names)
        return {"alert_policy_present": present, "routes": bool(policies), "_policies": names}
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _read_detective_metrics(logging_metrics, project: str) -> dict:
    """log-based metrics present (SI-4/CA-7 high-risk-change detection)."""
    try:
        metrics = list(logging_metrics.list_log_metrics(parent=f"projects/{project}"))
        present = [m.name for m in metrics]
        return {"present": present, "required": _REQUIRED_DETECTIVE_RULES}
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


# --- orchestration -----------------------------------------------------------


def collect(config: Config, run_id: str, *, clients: dict | None = None) -> list[EvidenceRecord]:
    """Collect Collector-1 evidence for the configured project (read-only).

    Returns stamped EvidenceRecords (PASS/FAIL/UNKNOWN). Pass `clients` to inject
    fakes in tests; otherwise real read-only GCP clients are built.
    """
    cl = clients or _clients()
    project = config.project
    region = config.region or "global"
    central = f"aegis-central-logs-{project}"
    records: list[EvidenceRecord] = []

    def res(rtype: str, rid: str, rregion: str = region) -> Resource:
        return Resource(project=project, region=rregion, type=rtype, id=rid)

    # AU-2 + data_access (from auditConfigs)
    ac = _read_audit_configs(cl["crm"], project)
    records.append(
        _make(config, run_id, "AU-2", ["FedRAMP-High:AU-2", "SOC2:CC7.2"],
              res("project_audit_config", project),
              "cloudresourcemanager.projects.getIamPolicy", ac, "AU-2")
    )
    if "error" not in ac:
        lt = ac.get("_log_types", [])
        da_raw = {"eligible": True, "data_read": "DATA_READ" in lt, "data_write": "DATA_WRITE" in lt}
    else:
        da_raw = {"error": ac["error"]}
    records.append(
        _make(config, run_id, "AU-2", ["FedRAMP-High:AU-2", "SOC2:C1.1"],
              res("data_access_config", project),
              "cloudresourcemanager.projects.getIamPolicy", da_raw, "data_access")
    )

    # AU-6 export completeness (org aggregated sink)
    sink_raw = _read_org_sink(cl["logging_config"], config.org_id, "aegis-org-sink")
    records.append(
        _make(config, run_id, "AU-6", ["FedRAMP-High:AU-6(3)", "SOC2:CC7.2"],
              res("logging_org_sink", "aegis-org-sink"),
              "logging.organizations.sinks.get", sink_raw, "sink")
    )

    # Central log bucket → AU-11 retention, SC-28(1) crypto, AU-9(4) access
    bucket_raw = _read_bucket(cl["storage"], central)
    records.append(
        _make(config, run_id, "AU-11", ["FedRAMP-High:AU-11", "SOC2:C1.1", "SOC2:C1.2"],
              res("logging_sink_destination", f"gs://{central}"),
              "storage.buckets.get", bucket_raw, "AU-11")
    )
    records.append(
        _make(config, run_id, "SC-28(1)", ["FedRAMP-High:SC-28(1)", "FedRAMP-High:SC-13"],
              res("logging_sink_destination", f"gs://{central}"),
              "storage.buckets.get", bucket_raw, "SC-28(1)")
    )
    records.append(
        _make(config, run_id, "AU-9(4)", ["FedRAMP-High:AU-9(4)", "SOC2:CC6.3"],
              res("logging_sink_destination", f"gs://{central}"),
              "storage.buckets.getIamPolicy", bucket_raw, "AU-9(4)")
    )

    # AU-5(2) failure-alert policy exists
    alert_raw = _read_alert_policies(cl["monitoring"], project)
    records.append(
        _make(config, run_id, "AU-5(2)", ["FedRAMP-High:AU-5(2)", "SOC2:CC7.2"],
              res("monitoring_alert_policy", project),
              "monitoring.alertPolicies.list", alert_raw, "AU-5(2)")
    )

    # SI-4 / CA-7 high-risk-change detective metrics present
    det_raw = _read_detective_metrics(cl["logging_metrics"], project)
    records.append(
        _make(config, run_id, "SI-4", ["FedRAMP-High:SI-4", "FedRAMP-High:CA-7"],
              res("logging_metric", project),
              "logging.projects.metrics.list", det_raw, "detection_rule")
    )

    return records
