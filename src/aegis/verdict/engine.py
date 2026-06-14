"""Pure verdict functions: ``raw_observation -> (assessment, reason)``.

CONTRACT (PRD §3, §6 — enforced by the `verifier` subagent and the CI/hook tests):
  * Every verdict is a PURE function of ``raw_observation``. No I/O, no clock,
    no randomness, no network, no global state. Recomputable at read time
    (re-performance asserts equality).
  * UNKNOWN is first-class and NEVER silent: any permission/API error in the
    observation yields UNKNOWN — never PASS (removing read access must not look
    like compliance; PRD edge-case 4).

These functions are the canonical implementation of the PRD §3 verdict-example
table, which doubles as the deterministic test suite (`tests/verdict/`).
"""

from __future__ import annotations

from typing import Callable

# (assessment, reason)
Verdict = tuple[str, str]

POLICY_RETENTION_MIN_SECONDS = 365 * 24 * 3600  # ≥365d (exercise canonical, PRD §15)
_CROSS_REGION_DESTS = {"dual-region", "multi-region", "cross-region"}


def _is_error(raw: dict) -> bool:
    """True when the observation represents a failed/denied read → UNKNOWN."""
    if not isinstance(raw, dict):
        return False
    if raw.get("error"):
        return True
    return (raw.get("status_code") or raw.get("http_status")) in (401, 403, 429)


def _unknown(raw: dict) -> Verdict:
    detail = raw.get("error") or raw.get("status_code") or raw.get("http_status")
    return "UNKNOWN", f"loss of visibility ({detail}) — never PASS"


# --- Collector 1: Audit Logging & Retention Integrity ------------------------


def au_2(raw: dict) -> Verdict:
    """AU-2: org/project audit logging enabled, no exemptions."""
    if _is_error(raw):
        return _unknown(raw)
    if not raw.get("auditConfigs_present"):
        return "FAIL", "required audit config absent"
    exempted = raw.get("exemptedMembers", [])
    if exempted:
        return "FAIL", f"exempted member breaks coverage: {exempted}"
    return "PASS", "required config, no exemptions"


def au_11(raw: dict) -> Verdict:
    """AU-11: log retention ≥365d AND immutable (retention lock)."""
    if _is_error(raw):
        return _unknown(raw)
    seconds = raw.get("retention_seconds", 0)
    locked = raw.get("retention_locked", raw.get("locked", False))
    meets_duration = seconds >= POLICY_RETENTION_MIN_SECONDS
    if meets_duration and locked:
        return "PASS", "≥365d and locked"
    if meets_duration and not locked:
        return "FAIL", "unlocked ≠ immutable"
    days = seconds // 86400
    if not meets_duration and not locked:
        return "FAIL", f"retention {days}d < 365d policy AND retention policy not locked"
    return "FAIL", f"retention {days}d < 365d policy"


def sc_28_1(raw: dict) -> Verdict:
    """SC-28(1): encryption at rest meets org param (FIPS; CMEK if required)."""
    if _is_error(raw):
        return _unknown(raw)
    kms = raw.get("kms", "none")
    required_cmek = raw.get("required_cmek", False)
    if kms == "none":
        return "FAIL", "required CMEK absent" if required_cmek else "no encryption key configured"
    if required_cmek and kms != "customer-managed":
        return "FAIL", "required CMEK absent (key is not customer-managed)"
    if raw.get("fips_validated", False):
        return "PASS", "FIPS-validated per org param (CMEK not required)"
    return "FAIL", "encryption key not FIPS-validated"


def au_9_3(raw: dict) -> Verdict:
    """AU-9(3): integrity of audit info — per-record hash re-verify + bucket lock."""
    if _is_error(raw):
        return _unknown(raw)
    matches = raw.get("recomputed_hash") == raw.get("stored_hash")
    locked = raw.get("bucket_locked", False)
    if matches and locked:
        return "PASS", "integrity of audit info intact (crypto-integrity mechanism)"
    if not matches:
        return "FAIL", "hash mismatch — record altered"
    return "FAIL", "bucket not locked — immutability not enforced"


def log_export(raw: dict) -> Verdict:
    """AU-6 / sink: all children routed to the central sink, no silent exclusion."""
    if _is_error(raw):
        return _unknown(raw)
    if not raw.get("include_children"):
        return "FAIL", "include_children false — child projects not routed"
    exclusions = raw.get("exclusions", [])
    if exclusions:
        return "FAIL", f"unexpected exclusion filter: {exclusions}"
    return "PASS", "routes all children, no silent exclusion"


def data_access(raw: dict) -> Verdict:
    """AU-2/CC7.2/C1.1: Data Access logging on a type+environment eligible store."""
    if _is_error(raw):
        return _unknown(raw)
    if not raw.get("eligible"):
        return "PASS", "not eligible — out of scope"
    if raw.get("data_read") and raw.get("data_write"):
        return "PASS", "eligible store has DATA_READ/WRITE on"
    return "FAIL", "eligible store has Data Access logging off — label cannot exempt"


def au_3(raw: dict) -> Verdict:
    """AU-3 / AU-3(1): audit records capture required content (what/when/where/
    who/outcome/source).

    Deterministic proxy: an ENABLED Cloud Audit Log entry structurally always
    carries all six content elements (methodName, timestamp, resource,
    authenticationInfo.principalEmail, status, serviceName), so content coverage
    reduces to required log-TYPE coverage — which the collector already reads. No
    payload inspection (read-cheap, pure, recomputable). Admin Activity is
    always-on in GCP, so ADMIN_READ is covered when `admin_activity_always_on`.
    A missing policy floor (`required_log_types`) must not synthesize a PASS.
    """
    if _is_error(raw):
        return _unknown(raw)
    required = raw.get("required_log_types")
    if not required:  # missing policy floor must not produce a false PASS
        return "UNKNOWN", "required_log_types policy parameter absent — never PASS"
    enabled = set(raw.get("enabled_log_types", []))
    if raw.get("admin_activity_always_on"):
        enabled.add("ADMIN_READ")  # Admin Activity cannot be disabled in GCP
    missing = [t for t in required if t not in enabled]
    if not missing:
        return "PASS", "all required event-class log types enabled — content captured"
    return "FAIL", f"audit-content gap: log types not enabled {missing}"


def _is_system_principal(member: str) -> bool:
    """True for non-human, platform-managed principals that legitimately hold
    access to the log/evidence buckets: GCP project basic roles and Google-managed
    service agents (incl. the org log-sink writer ``service-org-*@gcp-sa-logging``).

    A human (``user:``/``group:``/``domain:``) or ``allUsers``/``allAuthenticatedUsers``
    is NEVER a system principal — those are the broad grants AU-9(4) must catch. Pure
    string classification (no I/O) so the verdict stays recomputable.
    """
    if member in ("allUsers", "allAuthenticatedUsers"):
        return False
    # Project basic roles expand to expected platform principals, not a broad grant.
    if member.startswith(("projectOwner:", "projectEditor:", "projectViewer:")):
        return True
    if member.startswith("serviceAccount:"):
        email = member.split(":", 1)[1]
        if email.endswith(".gserviceaccount.com") and (
            # Google-managed service agents: service-<n>@gcp-sa-*, *@cloudservices, *@system
            email.startswith("service-")
            or "gcp-sa-" in email
            or email.endswith("@cloudservices.gserviceaccount.com")
            or email.endswith("@system.gserviceaccount.com")
        ):
            return True
    return False


def au_9_4(raw: dict) -> Verdict:
    """AU-9(4): access to logs restricted to a privileged subset.

    Privileged = the explicit ``privileged_set`` (e.g. the aegis runtime SAs the
    collector passes) UNION the platform-managed system principals
    (``_is_system_principal``). Any remaining member — a human, ``allUsers``, or an
    unrecognized service account — is a broad grant → FAIL.
    """
    if _is_error(raw):
        return _unknown(raw)
    # A failed IAM read must NOT look like an empty (compliant) member set —
    # loss of visibility is UNKNOWN, never PASS (PRD edge-case 4).
    if raw.get("iam_error") or raw.get("members") is None:
        return "UNKNOWN", f"IAM read failed ({raw.get('iam_error')}) — never PASS"
    privileged = set(raw.get("privileged_set", []))
    extras = sorted(
        m
        for m in raw.get("members", [])
        if m not in privileged and not _is_system_principal(m)
    )
    if not extras:
        return "PASS", "read access ⊆ privileged set"
    return "FAIL", f"broad grant: {extras}"


def au_5_2(raw: dict) -> Verdict:
    """AU-5(2): real-time logging-failure alert policy exists and routes."""
    if _is_error(raw):
        return _unknown(raw)
    if raw.get("alert_policy_present") and raw.get("routes"):
        return "PASS", "real-time failure-alert policy exists and routes"
    return "FAIL", "logging-failure alert policy absent or unrouted"


def detection_rule(raw: dict) -> Verdict:
    """SI-4/CA-7/AU-6(5): high-risk-change detection rules present."""
    if _is_error(raw):
        return _unknown(raw)
    present = set(raw.get("present", []))
    required = raw.get("required", [])
    missing = [r for r in required if r not in present]
    if not missing:
        return "PASS", "all high-risk-change detective rules present"
    return "FAIL", f"missing detective rules: {missing}"


def prevention(raw: dict) -> Verdict:
    """CM-5/AC-6(9): preventive deny/org-policy present with monitored break-glass."""
    if _is_error(raw):
        return _unknown(raw)
    if not raw.get("deny_policy_present"):
        return "FAIL", "no preventive deny/org-policy"
    if raw.get("breakglass_monitored"):
        return "PASS", "deny policy attached with monitored break-glass"
    return "FAIL", "deny policy present but break-glass unmonitored"


# --- Collector 2: Backup & Restore Validation --------------------------------


def cp_9(raw: dict) -> Verdict:
    """CP-9: ≥3 copies / ≥1 online OR the equivalent-alternative posture."""
    if _is_error(raw):
        return _unknown(raw)
    copies = raw.get("retained_copies", 0)
    online = raw.get("online", 0)
    if copies >= 3 and online >= 1 and raw.get("schedule"):
        return "PASS", "≥3 copies, ≥1 online, cadence met"
    dest = raw.get("dest", "")
    cross_region = dest in _CROSS_REGION_DESTS
    if raw.get("automated") and raw.get("pitr") and cross_region:
        return "PASS", "equivalent-alternative posture (PITR + cross/dual-region)"
    return "FAIL", "neither ≥3 copies nor equivalent-alternative"


def cp_9_freshness(raw: dict) -> Verdict:
    """CP-9 freshness: PITR-aware recovery-point currency vs RPO."""
    if _is_error(raw):
        return _unknown(raw)
    if raw.get("pitr") and raw.get("binlog_current"):
        return "PASS", "PITR recovery-point current despite full-backup age"
    age = raw.get("last_backup_age_h", float("inf"))
    rpo = raw.get("rpo_h", 0)
    if age <= rpo:
        return "PASS", f"last backup {age}h within RPO {rpo}h"
    return "FAIL", f"stale beyond RPO ({age}h > {rpo}h), no current recovery point"


def cp_9_2_restore(raw: dict) -> Verdict:
    """CP-9(2): sampled test restore + integrity invariant within SLA.

    The integrity invariant is a row-count comparison (a seeded table) of the
    source vs the restored instance. If the row-count could NOT be reliably
    verified (e.g. the Cloud SQL Auth Proxy / seed path was unavailable, so the
    harness emits `row_count_unverified` or omits `row_count_match`), the restore
    is UNKNOWN — never a PASS synthesized from the weaker "db-present" check.
    Loss of verification ≠ compliance (PRD edge-case 4).
    """
    if _is_error(raw):
        return _unknown(raw)
    ok = raw.get("restore") == "success" or raw.get("restore_success")
    within_sla = raw.get("elapsed_within_sla", raw.get("elapsed_lt_sla"))
    match = raw.get("row_count_match")
    if not ok:
        return "FAIL", "restore did not succeed"
    if not within_sla:
        return "FAIL", "restore exceeded SLA"
    if raw.get("row_count_unverified") or match is None:
        return "UNKNOWN", "restore succeeded but row-count integrity unverified — never PASS"
    if not match:
        return "FAIL", "restore integrity invariant failed (row-count mismatch)"
    return "PASS", "sampled restore + integrity invariant (row-count)"


def backup_retention(raw: dict) -> Verdict:
    """CP-9/SI-12: backup retention meets the required retention policy."""
    if _is_error(raw):
        return _unknown(raw)
    required = raw.get("required_backups")
    if not required:  # missing/zero policy floor must not produce a false PASS
        return "UNKNOWN", "required_backups policy parameter absent — never PASS"
    retained = raw.get("retained_backups", 0)
    if retained >= required:
        return "PASS", f"retained {retained} ≥ policy {required}"
    return "FAIL", f"retained {retained} < required {required}"


def backup_encryption(raw: dict) -> Verdict:
    """CP-9(8)/SC-13/SC-28: encryption of backups meets org param (FIPS; CMEK if required)."""
    if _is_error(raw):
        return _unknown(raw)
    kms = raw.get("kms", "none")
    required_cmek = raw.get("required_cmek", False)
    if kms == "none":
        return "FAIL", "required CMEK absent" if required_cmek else "backups not encrypted"
    if required_cmek and kms != "customer-managed":
        return "FAIL", "required CMEK absent"
    if raw.get("fips_validated", False):
        return "PASS", "backups FIPS-validated per org param"
    return "FAIL", "backup encryption not FIPS-validated"


def offsite_region(raw: dict) -> Verdict:
    """CP-6/CP-9(5): backup region-separated from the primary region."""
    if _is_error(raw):
        return _unknown(raw)
    backup_region = raw.get("backup_region")
    primary_region = raw.get("primary_region")
    if not backup_region:
        return "FAIL", "no offsite backup location"
    if backup_region != primary_region:
        return "PASS", "backup region-separated from primary"
    return "FAIL", "backup co-located with primary"


# --- Section 3: Completeness & Accuracy (the IPE differentiator) --------------


def completeness(raw: dict) -> Verdict:
    """Two-source reconciliation: CAI vs list-API population (run-level)."""
    if _is_error(raw):
        return _unknown(raw)
    cai = raw.get("cai", 0)
    list_api = raw.get("list_api", 0)
    if cai == list_api:
        return "PASS", "sources agree — completeness demonstrated"
    return "FAIL", f"source disagreement — {abs(cai - list_api)} unaccounted (run FAIL)"


def enrollment(raw: dict) -> Verdict:
    """Backup-eligible resource with no backup → high-visibility FINDING (not run-FAIL)."""
    if _is_error(raw):
        return _unknown(raw)
    if raw.get("backup_config") in (None, "none"):
        return "FINDING", "backup-eligible, no backup → unenrolled"
    return "PASS", "enrolled with compliant backup"


# Dispatch registry. Some controls have multiple aspects (CP-9 posture vs
# freshness vs restore) keyed distinctly so a collector can request the right fn.
VERDICTS: dict[str, Callable[[dict], Verdict]] = {
    "AU-2": au_2,
    "AU-11": au_11,
    "SC-28(1)": sc_28_1,
    "AU-9(3)": au_9_3,
    "AU-6": log_export,
    "sink": log_export,
    "data_access": data_access,
    "AU-3": au_3,
    "AU-9(4)": au_9_4,
    "AU-5(2)": au_5_2,
    "detection_rule": detection_rule,
    "prevention": prevention,
    "CP-9": cp_9,
    "CP-9:freshness": cp_9_freshness,
    "CP-9(2)": cp_9_2_restore,
    "backup_retention": backup_retention,
    "CP-9(8)": backup_encryption,
    "offsite_region": offsite_region,
    "completeness": completeness,
    "enrollment": enrollment,
}


def verdict_for(key: str, raw: dict) -> Verdict:
    """Look up and apply the pure verdict function for a control/aspect key."""
    try:
        fn = VERDICTS[key]
    except KeyError as exc:  # pragma: no cover - defensive
        raise KeyError(f"no verdict function registered for {key!r}") from exc
    return fn(raw)
