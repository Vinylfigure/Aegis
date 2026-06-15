"""Static control catalog — executive metadata keyed by control_id (pure, no I/O).

The BigQuery index is navigation-only; framework refs and the plain-language control
element are a deterministic function of `control_id`, so they live here rather than in
the evidence. `render_config` turns a resource's `raw_observation` (the CURRENT
configuration captured in the WORM object) into human-readable label/value pairs so the
dashboard shows what each resource looks like and whether it meets the control — without
dumping raw JSON. Several aspects share a control_id (e.g. CP-9 enrollment / posture /
freshness / retention); rendering is field-driven, so each aspect-record renders the
fields it actually carries.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

DOMAIN_AUDIT = "Audit Logging & Retention Integrity"
DOMAIN_BACKUP = "Backup & Restore Validation"


@dataclass(frozen=True)
class Control:
    element: str          # plain-language: what the control requires
    fedramp: str          # FedRAMP-High control ref(s)
    soc2: str             # SOC 2 ref(s), "" if none
    domain: str           # which of the two evidence collectors
    captured: str         # what evidence is captured, in words
    verdict: str          # one-line PASS/FAIL/UNKNOWN logic
    responsibility: str   # "entity" (customer-configured) | "inherited" (GCP substrate)


_UNKNOWN = Control(
    element="(uncatalogued control)", fedramp="", soc2="", domain="",
    captured="", verdict="", responsibility="entity",
)

CATALOG: dict[str, Control] = {
    # --- Collector 1: Audit Logging & Retention Integrity --------------------
    "AU-2": Control(
        element="Organization/project audit logging is enabled with no exemptions; "
                "Data Access logging is on for regulated data stores.",
        fedramp="AU-2", soc2="CC7.2 · C1.1", domain=DOMAIN_AUDIT,
        captured="Audit-config presence, exempted members, and DATA_READ/DATA_WRITE on "
                 "regulated-labelled stores.",
        verdict="PASS when audit config is present with no exemptions and eligible stores "
                "have Data Access logging on; UNKNOWN on read error.",
        responsibility="entity"),
    "AU-3": Control(
        element="Audit records capture the required content: who, when, what, where, "
                "outcome and source.",
        fedramp="AU-3 · AU-3(1)", soc2="CC7.2", domain=DOMAIN_AUDIT,
        captured="Enabled vs required event-class log types (ADMIN_READ is always-on in GCP).",
        verdict="PASS when every required event-class log type is enabled; UNKNOWN when the "
                "policy floor is absent or on read error.",
        responsibility="entity"),
    "AU-5(2)": Control(
        element="A real-time alert fires when audit logging itself fails.",
        fedramp="AU-5(2)", soc2="CC7.2", domain=DOMAIN_AUDIT,
        captured="Presence of a logging-failure alert policy and whether it routes.",
        verdict="PASS when the alert policy exists and routes; UNKNOWN on read error.",
        responsibility="entity"),
    "AU-6": Control(
        element="Logs from all projects are exported to a central destination with no "
                "silent exclusions.",
        fedramp="AU-6(3)", soc2="CC7.2", domain=DOMAIN_AUDIT,
        captured="Org sink include-children flag and any exclusion filters.",
        verdict="PASS when children are included and there are no exclusions; UNKNOWN on "
                "read error.",
        responsibility="entity"),
    "AU-9(3)": Control(
        element="Integrity of stored audit evidence — cryptographic re-verification over "
                "a write-once store.",
        fedramp="AU-9(3) · AU-10", soc2="", domain=DOMAIN_AUDIT,
        captured="Recomputed vs stored SHA-256 of a sampled record and the bucket lock state.",
        verdict="PASS when the hash re-verifies and the bucket is retention-locked; FAIL on "
                "mismatch or unlocked; UNKNOWN on read error.",
        responsibility="entity"),
    "AU-9(4)": Control(
        element="Access to the audit logs is restricted to a privileged subset.",
        fedramp="AU-9(4)", soc2="CC6.3", domain=DOMAIN_AUDIT,
        captured="The bucket's IAM members vs the allowed privileged set.",
        verdict="PASS when members are within the privileged set (system principals "
                "excepted); FAIL on a broad grant; UNKNOWN when IAM is unreadable.",
        responsibility="entity"),
    "AU-11": Control(
        element="Audit logs are retained for at least 365 days and are immutable.",
        fedramp="AU-11", soc2="C1.1 · C1.2", domain=DOMAIN_AUDIT,
        captured="Retention period (seconds) and whether the retention policy is locked.",
        verdict="PASS when retention ≥ 365d AND locked; FAIL otherwise; UNKNOWN on read error.",
        responsibility="entity"),
    "SC-28(1)": Control(
        element="Audit evidence is encrypted at rest to the organization's standard.",
        fedramp="SC-28(1) · SC-13", soc2="", domain=DOMAIN_AUDIT,
        captured="Encryption key type and FIPS validation (CMEK if required by policy).",
        verdict="PASS when FIPS-validated per org param (CMEK if required); FAIL otherwise; "
                "UNKNOWN on read error.",
        responsibility="inherited"),
    "CM-5": Control(
        element="Preventive guardrails (IAM Deny / Org Policy) restrict unauthorized change, "
                "with monitored break-glass.",
        fedramp="CM-5 · AC-6(9)", soc2="", domain=DOMAIN_AUDIT,
        captured="Presence of deny/org-policy guardrails and break-glass monitoring.",
        verdict="PASS when a preventive policy is present and break-glass is monitored; FAIL "
                "otherwise; UNKNOWN when both reads fail.",
        responsibility="entity"),
    "SI-4": Control(
        element="High-risk change is detected (audit-config changes, evidence-bucket IAM, "
                "sink deletions).",
        fedramp="SI-4 · CA-7", soc2="", domain=DOMAIN_AUDIT,
        captured="Present vs required log-based detection metrics.",
        verdict="PASS when all required detection rules are present; FAIL otherwise; UNKNOWN "
                "on read error.",
        responsibility="entity"),
    # --- Collector 2: Backup & Restore Validation ----------------------------
    "CP-9": Control(
        element="Required systems are backed up: ≥3 copies / ≥1 online (or PITR + "
                "cross-region), fresh within RPO, retained, and enrolled.",
        fedramp="CP-9 · SI-12 · CP-6(2)", soc2="A1.2", domain=DOMAIN_BACKUP,
        captured="Enrollment, copy posture (copies/online/schedule/PITR/destination), "
                 "recovery-point freshness vs RPO, and retained-backup count.",
        verdict="PASS when the copy posture, freshness and retention all meet policy; "
                "FINDING when an eligible resource is unenrolled; UNKNOWN on read error.",
        responsibility="entity"),
    "CP-9(2)": Control(
        element="A sampled test restore succeeds within SLA and a row-count integrity "
                "invariant holds.",
        fedramp="CP-9(2)", soc2="A1.3", domain=DOMAIN_BACKUP,
        captured="Restore result, elapsed-within-SLA, and the source-vs-restored row-count match.",
        verdict="PASS when restore succeeds within SLA and row counts match; UNKNOWN when "
                "the row-count could not be verified (never a synthesized PASS).",
        responsibility="entity"),
    "CP-9(8)": Control(
        element="Backups are encrypted to the organization's standard.",
        fedramp="CP-9(8) · SC-28", soc2="", domain=DOMAIN_BACKUP,
        captured="Backup encryption key type and FIPS validation (CMEK if required).",
        verdict="PASS when FIPS-validated per org param (CMEK if required); FAIL otherwise; "
                "UNKNOWN on read error.",
        responsibility="inherited"),
    "CP-6": Control(
        element="Backups are region-separated from the primary (offsite).",
        fedramp="CP-6 · CP-9(5)", soc2="", domain=DOMAIN_BACKUP,
        captured="Backup region vs primary region.",
        verdict="PASS when the backup region differs from the primary; FAIL when co-located "
                "or absent; UNKNOWN on read error.",
        responsibility="entity"),
}


def control_meta(control_id: str) -> Control:
    """Catalog entry for a control_id, or a safe placeholder if uncatalogued."""
    return CATALOG.get(control_id, _UNKNOWN)


def frameworks_for(control_id: str) -> list[str]:
    """Which framework families reference this control (for framework filtering)."""
    c = control_meta(control_id)
    out = []
    if c.fedramp:
        out.append("FedRAMP-High")
    if c.soc2:
        out.append("SOC 2")
    return out


# --- configuration rendering -------------------------------------------------

def _yesno(v) -> str:
    return "yes" if v else "no"


def _days(seconds) -> str:
    try:
        return f"{int(seconds) // 86400}d"
    except (TypeError, ValueError):
        return str(seconds)


def _csv(v) -> str:
    return ", ".join(v) if isinstance(v, list) else str(v)


def _list_or_none(v) -> str:
    return ", ".join(v) if isinstance(v, list) and v else ("none" if isinstance(v, list) else str(v))


def _count(v) -> str:
    return str(len(v)) if isinstance(v, list) else str(v)


def _hours(v) -> str:
    return "∞" if v == float("inf") else f"{v}h"


def _str(v) -> str:
    return str(v)


# raw_observation key -> (human label, formatter). Shared across controls/aspects;
# render only the keys present in a given record, so multi-aspect controls just work.
FIELD_LABELS: dict[str, tuple[str, callable]] = {
    "auditConfigs_present": ("Audit config present", _yesno),
    "exemptedMembers": ("Exempted members", _list_or_none),
    "eligible": ("Data-Access in scope", _yesno),
    "data_read": ("DATA_READ enabled", _yesno),
    "data_write": ("DATA_WRITE enabled", _yesno),
    "enabled_log_types": ("Enabled log types", _csv),
    "required_log_types": ("Required log types", _csv),
    "alert_policy_present": ("Failure-alert policy", _yesno),
    "routes": ("Alert routes", _yesno),
    "include_children": ("Includes child projects", _yesno),
    "exclusions": ("Log exclusions", _list_or_none),
    "destination": ("Sink destination", _str),
    "recomputed_hash": ("Recomputed hash", _str),
    "stored_hash": ("Stored hash", _str),
    "bucket_locked": ("Evidence bucket locked", _yesno),
    "members": ("Principals with access", _count),
    "deny_policy_present": ("Preventive deny/org-policy", _yesno),
    "breakglass_monitored": ("Break-glass monitored", _yesno),
    "present": ("Detection rules present", _count),
    "required": ("Detection rules required", _count),
    "retention_seconds": ("Retention", _days),
    "retention_locked": ("Retention locked", _yesno),
    "kms": ("Encryption key", _str),
    "fips_validated": ("FIPS-validated", _yesno),
    "required_cmek": ("CMEK required", _yesno),
    # backup
    "type": ("Resource type", _str),
    "backup_config": ("Backup configured", _str),
    "retained_copies": ("Retained copies", _str),
    "online": ("Online copies", _str),
    "schedule": ("Schedule", _str),
    "automated": ("Automated", _yesno),
    "pitr": ("Point-in-time recovery", _yesno),
    "dest": ("Backup destination", _str),
    "last_backup_age_h": ("Last backup age", _hours),
    "rpo_h": ("RPO", _hours),
    "binlog_current": ("Binlog current", _yesno),
    "retained_backups": ("Retained backups", _str),
    "required_backups": ("Required backups", _str),
    "backup_region": ("Backup region", _str),
    "primary_region": ("Primary region", _str),
    "restore": ("Restore result", _str),
    "restore_success": ("Restore succeeded", _yesno),
    "elapsed_within_sla": ("Within restore SLA", _yesno),
    "row_count_match": ("Row-count integrity", _yesno),
    "row_count_unverified": ("Row-count unverified", _yesno),
}


# resource.type → auditor-friendly label (what the resource IS).
TYPE_LABELS: dict[str, str] = {
    "sqladmin.Instance": "Cloud SQL instance",
    "compute.Disk": "Compute disk",
    "restore_test": "Restore test",
    "project_audit_config": "Project audit config",
    "data_access_config": "Data Access logging config",
    "audit_content_config": "Audit content config",
    "preventive_guardrails": "Preventive guardrails (IAM Deny / Org Policy)",
    "monitoring_alert_policy": "Monitoring alert policy",
    "logging_metric": "Log-based detection metric",
    "logging_org_sink": "Organization log sink",
    "logging_sink_destination": "Central log bucket",
    "evidence_store": "Evidence bucket (WORM)",
}


def type_label(resource_type: str) -> str:
    """Friendly label for a resource.type; falls back to the raw type."""
    return TYPE_LABELS.get(resource_type, resource_type or "resource")


# Per-resource-type audit-log targeting: how to find the CHANGE events (who/when) for a
# resource in Cloud Audit Admin Activity logs. `gcp_resource_type` narrows the Logs
# Explorer/API filter; `methods` is a regex of the mutating methods that flip the control.
# Project-level config objects key off SetIamPolicy on the project rather than a name.
_AUDIT_TARGET: dict[str, dict] = {
    "sqladmin.Instance": {"gcp_resource_type": "cloudsql_database",
                          "methods": "cloudsql.instances.(update|patch|create|delete)"},
    "compute.Disk": {"gcp_resource_type": "gce_disk",
                     "methods": "(compute.disks|compute.resourcePolicies|compute.snapshots).*"},
    "logging_sink_destination": {"gcp_resource_type": "gcs_bucket",
                                 "methods": "storage.(buckets|setIamPermissions).*"},
    "evidence_store": {"gcp_resource_type": "gcs_bucket",
                       "methods": "storage.(buckets|setIamPermissions).*"},
    "logging_org_sink": {"gcp_resource_type": "logging_sink",
                         "methods": ".*(sink|Sink).*"},
}
# Project-config controls: the relevant change is an IAM/auditConfig SetIamPolicy on the project.
_PROJECT_CONFIG_TYPES = {
    "project_audit_config", "data_access_config", "audit_content_config",
    "preventive_guardrails", "monitoring_alert_policy", "logging_metric",
}


def audit_log_filter(project: str, region: str, resource_id: str, resource_type: str) -> str:
    """A Cloud Audit (Admin Activity) log filter for a resource's CHANGE events.

    Used both for the in-dashboard Cloud Logging read and the Logs Explorer deep-link, so
    the console shows exactly what the dashboard summarizes (who/when/method).
    """
    activity = f'logName="projects/{project}/logs/cloudaudit.googleapis.com%2Factivity"'
    if resource_type in _PROJECT_CONFIG_TYPES:
        # config lives in project IAM/auditConfig — the change is a SetIamPolicy.
        return f'{activity}\nprotoPayload.methodName=~"SetIamPolicy|.*[Ss]ink.*|.*[Mm]etric.*"'
    name = resource_id.replace("gs://", "")
    tgt = _AUDIT_TARGET.get(resource_type)
    parts = [activity]
    if name and name != "*":  # "*" is a synthetic whole-list-failure id — no resource filter
        parts.append(f'protoPayload.resourceName=~"{re.escape(name)}$"')
    if tgt:
        parts.append(f'protoPayload.methodName=~"{tgt["methods"]}"')
    return "\n".join(parts)


def render_config(raw_observation: dict) -> list[tuple[str, str]]:
    """Human-readable (label, value) pairs for a resource's CURRENT configuration.

    Renders only known, present, non-internal keys. An error observation (loss of
    visibility) surfaces as a single 'Read error' row so UNKNOWN is never hidden.
    """
    if not isinstance(raw_observation, dict):
        return []
    if raw_observation.get("error"):
        return [("Read error", str(raw_observation.get("error")))]
    out: list[tuple[str, str]] = []
    for key, (label, fmt) in FIELD_LABELS.items():
        if key in raw_observation:
            try:
                out.append((label, fmt(raw_observation[key])))
            except Exception:  # noqa: BLE001 — never let formatting break the view
                out.append((label, str(raw_observation[key])))
    return out
