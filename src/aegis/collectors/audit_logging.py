"""Collector 1 — Audit Logging & Retention Integrity (PRD §4, Coverage-Matrix §1).

READ-ONLY and idempotent. Each GCP read is wrapped so that any permission/API
error becomes a record with assessment UNKNOWN (never dropped — `gcp-collection.mdc`).
Verdicts are delegated to the PURE functions in `aegis.verdict`; this module only
gathers `raw_observation` and stamps records. GCP clients are imported LAZILY so
the module imports without the SDKs (CI/unit tests run on pytest only).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from urllib.parse import quote

from aegis.config import Config
from aegis.schema import EvidenceRecord, Resource, record_hash
from aegis.verdict import verdict_for

COLLECTOR_VERSION = "0.1.0"

# Aegis runtime SAs that legitimately hold read access to the log/evidence buckets
# (AU-9(4)). The verdict ALSO treats project basic roles + Google-managed service
# agents (incl. the org log-sink writer service-org-*@gcp-sa-logging) as privileged
# by pattern; this set adds the project-specific aegis identities.
_AEGIS_SA_NAMES = ("aegis-collector", "aegis-deployer", "aegis-scheduler")


def _aegis_privileged_set(project: str) -> list[str]:
    return sorted(
        f"serviceAccount:{name}@{project}.iam.gserviceaccount.com"
        for name in _AEGIS_SA_NAMES
    )


# CAI asset types this collector produces evidence for (event-driven scoping). A
# scoped run for any OTHER type collects nothing here (Collector 2 handles SQL/disk).
_BUCKET = "storage.googleapis.com/Bucket"
_SINK = "logging.googleapis.com/LogSink"
_PROJECT = "cloudresourcemanager.googleapis.com/Project"
AUDIT_ASSET_TYPES = {_BUCKET, _SINK, _PROJECT}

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
        "iam": discovery.build("iam", "v2", cache_discovery=False),
        "orgpolicy": discovery.build("orgpolicy", "v2", cache_discovery=False),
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


def _read_bucket(storage_client, bucket_name: str, privileged_set: list[str]) -> dict:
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
            "privileged_set": privileged_set,
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _read_evidence_integrity(storage_client, bucket_name: str) -> dict:
    """AU-9(3): re-performance + immutability of the evidence store.

    Samples one existing WORM evidence object, RECOMPUTES its SHA-256 from the raw
    observation + endpoint + timestamp (the same pure `record_hash` used at write
    time) and compares to the stored hash, then reads the bucket lock state. Any
    read failure → UNKNOWN (loss of visibility, never PASS).
    """
    try:
        b = storage_client.get_bucket(bucket_name)
        locked = bool(b.retention_policy_locked)
        sample = None
        for blob in storage_client.list_blobs(bucket_name, max_results=50):
            # Skip run-level objects (_runs/, _restore/); only re-verify record objects.
            if blob.name.endswith(".json") and not blob.name.startswith("_"):
                sample = blob
                break
        if sample is None:
            return {"error": "no_evidence_object_to_sample"}
        rec = json.loads(sample.download_as_bytes())
        recomputed = record_hash(
            rec["raw_observation"], rec["source_endpoint"], rec["collected_at"]
        )
        return {
            "recomputed_hash": recomputed,
            "stored_hash": rec.get("record_hash"),
            "bucket_locked": locked,
            "sampled_object": sample.name,
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _read_prevention(project: str, iam, orgpolicy) -> dict:
    """CM-5/AC-6(9): READ (evidence, don't author) preventive guardrails — IAM Deny
    policies + Org Policies on the project. Both reads failing → UNKNOWN; otherwise a
    truthful verdict (none configured → FAIL, surfaced honestly, not hidden).
    """
    deny_count: int | None = None
    orgpol_count: int | None = None
    errors: list[str] = []
    try:
        attach = quote(f"cloudresourcemanager.googleapis.com/projects/{project}", safe="")
        deny = iam.policies().listPolicies(parent=f"policies/{attach}/denypolicies").execute()
        deny_count = len(deny.get("policies", []))
    except Exception as exc:  # noqa: BLE001
        errors.append(f"deny:{type(exc).__name__}")
    try:
        pols = orgpolicy.projects().policies().list(parent=f"projects/{project}").execute()
        orgpol_count = len(pols.get("policies", []))
    except Exception as exc:  # noqa: BLE001
        errors.append(f"orgpolicy:{type(exc).__name__}")
    if deny_count is None and orgpol_count is None:
        return {"error": "prevention_read_failed", "detail": ";".join(errors)[:200]}
    return {
        "deny_policy_present": bool(deny_count) or bool(orgpol_count),
        "breakglass_monitored": False,  # break-glass monitoring is an org-config extension
        "_deny_count": deny_count or 0,
        "_orgpolicy_count": orgpol_count or 0,
        "_errors": errors,
    }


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


def _collect_project(
    config: Config,
    run_id: str,
    cl: dict,
    project: str,
    region: str,
    data_access_eligible: set[str] | None = None,
) -> list[EvidenceRecord]:
    """Per-PROJECT audit config: AU-2, data_access, CM-5, AU-5(2), SI-4.

    Each read is already individually wrapped (its helper returns an error dict →
    UNKNOWN) and the project block as a whole is re-wrapped by the caller so a denied
    read for ONE project never drops the other projects' records. `Resource.project`
    distinguishes every record so transitions stay keyed per project.
    """
    records: list[EvidenceRecord] = []

    def res(rtype: str, rid: str, rregion: str = region) -> Resource:
        return Resource(project=project, region=rregion, type=rtype, id=rid)

    # AU-2 + data_access (Project asset).
    ac = _read_audit_configs(cl["crm"], project)
    records.append(
        _make(config, run_id, "AU-2", ["FedRAMP-High:AU-2", "SOC2:CC7.2"],
              res("project_audit_config", project),
              "cloudresourcemanager.projects.getIamPolicy", ac, "AU-2")
    )
    if "error" not in ac:
        lt = ac.get("_log_types", [])
        # Eligibility is label-driven (Assumption 3): a project is in scope for Data
        # Access logging iff it holds a regulated-labelled data store. Unlabelled →
        # out of scope (the verdict returns PASS for eligible:False).
        da_raw = {"eligible": project in (data_access_eligible or set()),
                  "data_read": "DATA_READ" in lt,
                  "data_write": "DATA_WRITE" in lt}
        # AU-3 audit-content coverage: required event-class log types enabled (an
        # enabled Cloud Audit Log entry structurally carries who/when/what/where/
        # outcome/source). Admin Activity is always-on in GCP.
        au3_raw = {"enabled_log_types": lt,
                   "required_log_types": ["ADMIN_READ", "DATA_READ", "DATA_WRITE"],
                   "admin_activity_always_on": True}
    else:
        da_raw = {"error": ac["error"]}
        au3_raw = {"error": ac["error"]}
    records.append(
        _make(config, run_id, "AU-2", ["FedRAMP-High:AU-2", "SOC2:C1.1"],
              res("data_access_config", project),
              "cloudresourcemanager.projects.getIamPolicy", da_raw, "data_access")
    )
    records.append(
        _make(config, run_id, "AU-3",
              ["FedRAMP-High:AU-3", "FedRAMP-High:AU-3(1)", "SOC2:CC7.2"],
              res("audit_content_config", project),
              "cloudresourcemanager.projects.getIamPolicy", au3_raw, "AU-3")
    )

    # CM-5 prevention — read IAM Deny + Org Policy guardrails (truthful FAIL if none)
    prev_raw = _read_prevention(project, cl["iam"], cl["orgpolicy"])
    records.append(
        _make(config, run_id, "CM-5", ["FedRAMP-High:CM-5", "FedRAMP-High:AC-6(9)"],
              res("preventive_guardrails", project),
              "iam.policies.listPolicies+orgpolicy.policies.list", prev_raw, "prevention")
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


def _project_unknowns(config: Config, run_id: str, project: str, region: str,
                      exc: Exception) -> list[EvidenceRecord]:
    """One UNKNOWN per per-project control when that project's block fails wholesale.

    A denied/failed read for ONE project becomes UNKNOWN for THAT project only —
    never PASS, never dropped, and never affecting the other projects.
    """
    err = _err(exc)

    def res(rtype: str, rid: str) -> Resource:
        return Resource(project=project, region=region, type=rtype, id=rid)

    return [
        _make(config, run_id, "AU-2", ["FedRAMP-High:AU-2", "SOC2:CC7.2"],
              res("project_audit_config", project),
              "cloudresourcemanager.projects.getIamPolicy", err, "AU-2"),
        _make(config, run_id, "AU-2", ["FedRAMP-High:AU-2", "SOC2:C1.1"],
              res("data_access_config", project),
              "cloudresourcemanager.projects.getIamPolicy", err, "data_access"),
        _make(config, run_id, "AU-3",
              ["FedRAMP-High:AU-3", "FedRAMP-High:AU-3(1)", "SOC2:CC7.2"],
              res("audit_content_config", project),
              "cloudresourcemanager.projects.getIamPolicy", err, "AU-3"),
        _make(config, run_id, "CM-5", ["FedRAMP-High:CM-5", "FedRAMP-High:AC-6(9)"],
              res("preventive_guardrails", project),
              "iam.policies.listPolicies+orgpolicy.policies.list", err, "prevention"),
        _make(config, run_id, "AU-5(2)", ["FedRAMP-High:AU-5(2)", "SOC2:CC7.2"],
              res("monitoring_alert_policy", project),
              "monitoring.alertPolicies.list", err, "AU-5(2)"),
        _make(config, run_id, "SI-4", ["FedRAMP-High:SI-4", "FedRAMP-High:CA-7"],
              res("logging_metric", project),
              "logging.projects.metrics.list", err, "detection_rule"),
    ]


def collect(
    config: Config,
    run_id: str,
    *,
    clients: dict | None = None,
    scope: dict | None = None,
    projects: list[str] | None = None,
    data_access_eligible: set[str] | None = None,
) -> list[EvidenceRecord]:
    """Collect Collector-1 evidence across the project fleet (read-only).

    Returns stamped EvidenceRecords (PASS/FAIL/UNKNOWN). Pass `clients` to inject
    fakes in tests; otherwise real read-only GCP clients are built. When `scope`
    is set (event-driven run), only the sections matching the changed asset type
    are collected — and nothing at all for non-audit asset types (e.g. SQL/disk),
    so a scoped run is narrow and fast.

    ORG-LEVEL controls (AU-6 org sink, the central-log-bucket trio AU-11/SC-28(1)/
    AU-9(4), and AU-9(3) evidence integrity) are evidenced ONCE for the host project.
    PER-PROJECT controls (AU-2, data_access, CM-5, AU-5(2), SI-4) are evaluated for
    EVERY project in `projects` (default `[config.project]`). Each project's block is
    independently wrapped: a denied/failed read for one project becomes UNKNOWN for
    that project only, never dropping the others.
    """
    scope_type = scope.get("asset_type") if scope else None
    if scope_type is not None and scope_type not in AUDIT_ASSET_TYPES:
        return []  # not an audit-logging asset — Collector 2 owns it

    def want(asset_type: str) -> bool:
        return scope_type is None or scope_type == asset_type

    cl = clients or _clients()
    project = config.project
    region = config.region or "global"
    central = f"aegis-central-logs-{project}"
    fleet = projects or [project]
    # Back-compat: callers that don't supply eligibility (single-project tests) keep
    # today's behaviour — the host project is eligible. Fleet callers pass the real
    # label-derived set (possibly empty → nothing eligible).
    eligible = data_access_eligible if data_access_eligible is not None else {project}
    records: list[EvidenceRecord] = []

    def res(rtype: str, rid: str, rregion: str = region) -> Resource:
        return Resource(project=project, region=rregion, type=rtype, id=rid)

    # --- ORG-LEVEL SINGLETONS (emitted ONCE, not per project) -----------------

    # AU-6 export completeness (org aggregated sink — LogSink asset).
    if want(_SINK):
        sink_raw = _read_org_sink(cl["logging_config"], config.org_id, "aegis-org-sink")
        records.append(
            _make(config, run_id, "AU-6", ["FedRAMP-High:AU-6(3)", "SOC2:CC7.2"],
                  res("logging_org_sink", "aegis-org-sink"),
                  "logging.organizations.sinks.get", sink_raw, "sink")
        )

    # Central log bucket → AU-11 retention, SC-28(1) crypto, AU-9(4) access, plus
    # AU-9(3) evidence-store integrity re-perform (all Bucket assets).
    if want(_BUCKET):
        bucket_raw = _read_bucket(cl["storage"], central, _aegis_privileged_set(project))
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

        # AU-9(3) integrity of audit info — re-perform a sampled WORM record's hash + lock state
        integ_raw = _read_evidence_integrity(cl["storage"], config.evidence_bucket)
        records.append(
            _make(config, run_id, "AU-9(3)", ["FedRAMP-High:AU-9(3)", "FedRAMP-High:AU-10"],
                  res("evidence_store", f"gs://{config.evidence_bucket}"),
                  "storage.objects.get+buckets.get", integ_raw, "AU-9(3)")
        )

    # --- PER-PROJECT CONTROLS (one set per project in the fleet) ---------------
    # AU-2 + data_access + CM-5 + AU-5(2) + SI-4 are project-level config (Project asset).
    if want(_PROJECT):
        for proj in fleet:
            try:
                records += _collect_project(config, run_id, cl, proj, region, eligible)
            except Exception as exc:  # noqa: BLE001 — one project failing → its records UNKNOWN
                records += _project_unknowns(config, run_id, proj, region, exc)

    return records
