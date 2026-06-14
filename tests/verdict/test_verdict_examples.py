"""The PRD §3 verdict-example table as the deterministic contract suite.

Each row is `(verdict_key, raw_observation, expected_assessment)`. These are the
canonical cases the panel can recompute from `raw_observation` — they are also
what the PreToolUse/Stop hooks and CI run on every change to prove determinism.
"""

import pytest

from aegis.verdict import verdict_for

CASES = [
    # control / aspect, raw_observation, expected assessment
    ("AU-2", {"auditConfigs_present": True, "exemptedMembers": []}, "PASS"),
    ("AU-2", {"auditConfigs_present": True, "exemptedMembers": ["user:x"]}, "FAIL"),
    ("AU-2", {"status_code": 403}, "UNKNOWN"),
    ("AU-11", {"retention_seconds": 31536000, "retention_locked": True}, "PASS"),
    ("AU-11", {"retention_seconds": 31536000, "retention_locked": False}, "FAIL"),
    ("AU-11", {"retention_seconds": 2592000, "retention_locked": False}, "FAIL"),
    ("SC-28(1)", {"kms": "google-managed", "fips_validated": True}, "PASS"),
    ("SC-28(1)", {"kms": "none", "required_cmek": True}, "FAIL"),
    (
        "AU-9(3)",
        {"recomputed_hash": "sha256:a", "stored_hash": "sha256:a", "bucket_locked": True},
        "PASS",
    ),
    (
        "AU-9(3)",
        {"recomputed_hash": "sha256:a", "stored_hash": "sha256:b", "bucket_locked": True},
        "FAIL",
    ),
    ("sink", {"include_children": True, "exclusions": []}, "PASS"),
    ("sink", {"include_children": True, "exclusions": ["resource.type=gce_instance"]}, "FAIL"),
    ("CP-9", {"retained_copies": 3, "online": 1, "schedule": "daily"}, "PASS"),
    ("CP-9", {"automated": True, "pitr": True, "dest": "dual-region", "online": 1}, "PASS"),
    ("CP-9", {"retained_copies": 1, "pitr": False}, "FAIL"),
    ("CP-9", {"status_code": 403}, "UNKNOWN"),
    ("CP-9:freshness", {"last_backup_age_h": 30, "rpo_h": 24, "pitr": False}, "FAIL"),
    (
        "CP-9:freshness",
        {"last_backup_age_h": 30, "rpo_h": 24, "pitr": True, "binlog_current": True},
        "PASS",
    ),
    ("CP-9:freshness", {"status_code": 403}, "UNKNOWN"),
    (
        "CP-9(2)",
        {"restore": "success", "row_count_match": True, "elapsed_within_sla": True},
        "PASS",
    ),
    ("CP-9(2)", {"restore": "fail", "row_count_match": True, "elapsed_within_sla": True}, "FAIL"),
    ("CP-9(2)", {"restore": "success", "row_count_match": False, "elapsed_within_sla": True}, "FAIL"),
    # restore succeeded but the row-count invariant could NOT be reliably verified
    # (Auth-Proxy/seed path unavailable) → UNKNOWN, never a db-present synthesized PASS.
    ("CP-9(2)", {"restore": "success", "row_count_unverified": True, "elapsed_within_sla": True}, "UNKNOWN"),
    ("CP-9(2)", {"restore": "success", "elapsed_within_sla": True}, "UNKNOWN"),  # no row-count at all
    ("CP-9(2)", {"status_code": 403}, "UNKNOWN"),
    ("completeness", {"cai": 42, "list_api": 42}, "PASS"),
    ("completeness", {"cai": 42, "list_api": 41}, "FAIL"),
    ("completeness", {"status_code": 403}, "UNKNOWN"),
    ("enrollment", {"type": "sqladmin.Instance", "backup_config": "daily"}, "PASS"),
    ("enrollment", {"type": "sqladmin.Instance", "backup_config": "none"}, "FINDING"),
    ("enrollment", {"status_code": 403}, "UNKNOWN"),
    # UNKNOWN rows for the remaining pre-existing controls (loss-of-visibility contract)
    ("AU-11", {"status_code": 403}, "UNKNOWN"),
    ("SC-28(1)", {"error": "PermissionDenied"}, "UNKNOWN"),
    ("AU-9(3)", {"status_code": 403}, "UNKNOWN"),
    ("sink", {"status_code": 403}, "UNKNOWN"),
    # AU-9(4): a failed IAM read must be UNKNOWN, never an empty/compliant member set
    ("AU-9(4)", {"members": None, "iam_error": "Forbidden", "privileged_set": []}, "UNKNOWN"),
    # data_access (AU-2/CC7.2/C1.1)
    ("data_access", {"eligible": True, "data_read": True, "data_write": True}, "PASS"),
    ("data_access", {"eligible": True, "data_read": True, "data_write": False}, "FAIL"),
    ("data_access", {"status_code": 403}, "UNKNOWN"),
    # AU-3 / AU-3(1) audit-content coverage (what/when/where/who/outcome/source →
    # required event-class log types enabled)
    ("AU-3", {"enabled_log_types": ["ADMIN_READ", "DATA_READ", "DATA_WRITE"],
              "required_log_types": ["ADMIN_READ", "DATA_READ", "DATA_WRITE"]}, "PASS"),
    ("AU-3", {"enabled_log_types": ["ADMIN_READ"],
              "required_log_types": ["ADMIN_READ", "DATA_READ", "DATA_WRITE"]}, "FAIL"),
    # always-on Admin Activity covers ADMIN_READ even when not listed
    ("AU-3", {"enabled_log_types": [], "admin_activity_always_on": True,
              "required_log_types": ["ADMIN_READ"]}, "PASS"),
    # missing policy floor → never PASS
    ("AU-3", {"enabled_log_types": ["ADMIN_READ", "DATA_READ", "DATA_WRITE"]}, "UNKNOWN"),
    ("AU-3", {"status_code": 403}, "UNKNOWN"),
    # AU-9(4) access restricted to privileged subset
    ("AU-9(4)", {"members": ["user:a"], "privileged_set": ["user:a", "user:b"]}, "PASS"),
    ("AU-9(4)", {"members": ["user:a", "user:x"], "privileged_set": ["user:a"]}, "FAIL"),
    ("AU-9(4)", {"status_code": 403}, "UNKNOWN"),
    # AU-9(4) system principals (project basic roles + Google-managed service agents,
    # incl. the log-sink writer) are privileged by pattern → a correctly-restricted
    # central log bucket reads PASS without enumerating them in privileged_set.
    (
        "AU-9(4)",
        {
            "members": [
                "projectOwner:aegis-8472",
                "projectEditor:aegis-8472",
                "projectViewer:aegis-8472",
                "serviceAccount:service-org-000000000000@gcp-sa-logging.iam.gserviceaccount.com",
            ],
            "privileged_set": [],
        },
        "PASS",
    ),
    # A human principal or allUsers is NEVER a system principal → broad-grant FAIL,
    # even alongside legitimate system principals.
    (
        "AU-9(4)",
        {"members": ["projectOwner:aegis-8472", "user:evil@example.com"], "privileged_set": []},
        "FAIL",
    ),
    ("AU-9(4)", {"members": ["allUsers"], "privileged_set": []}, "FAIL"),
    # An explicit aegis runtime SA in privileged_set is honored (collector passes these).
    (
        "AU-9(4)",
        {
            "members": ["serviceAccount:aegis-collector@aegis-8472.iam.gserviceaccount.com"],
            "privileged_set": ["serviceAccount:aegis-collector@aegis-8472.iam.gserviceaccount.com"],
        },
        "PASS",
    ),
    # AU-5(2) real-time logging-failure alert
    ("AU-5(2)", {"alert_policy_present": True, "routes": True}, "PASS"),
    ("AU-5(2)", {"alert_policy_present": True, "routes": False}, "FAIL"),
    ("AU-5(2)", {"status_code": 403}, "UNKNOWN"),
    # detection_rule (SI-4/CA-7/AU-6(5))
    ("detection_rule", {"present": ["sinks.delete", "setIamPolicy"], "required": ["sinks.delete"]}, "PASS"),
    ("detection_rule", {"present": ["sinks.delete"], "required": ["sinks.delete", "setIamPolicy"]}, "FAIL"),
    ("detection_rule", {"status_code": 403}, "UNKNOWN"),
    # prevention (CM-5/AC-6(9))
    ("prevention", {"deny_policy_present": True, "breakglass_monitored": True}, "PASS"),
    ("prevention", {"deny_policy_present": True, "breakglass_monitored": False}, "FAIL"),
    ("prevention", {"status_code": 403}, "UNKNOWN"),
    # backup_retention (CP-9/SI-12)
    ("backup_retention", {"retained_backups": 30, "required_backups": 14}, "PASS"),
    ("backup_retention", {"retained_backups": 7, "required_backups": 14}, "FAIL"),
    ("backup_retention", {"status_code": 403}, "UNKNOWN"),
    ("backup_retention", {"retained_backups": 5}, "UNKNOWN"),  # missing policy floor → never PASS
    # backup_encryption (CP-9(8)/SC-13/SC-28)
    ("CP-9(8)", {"kms": "google-managed", "fips_validated": True}, "PASS"),
    ("CP-9(8)", {"kms": "none", "required_cmek": True}, "FAIL"),
    ("CP-9(8)", {"status_code": 403}, "UNKNOWN"),
    # offsite_region (CP-6/CP-9(5))
    ("offsite_region", {"backup_region": "us-east1", "primary_region": "europe-west1"}, "PASS"),
    ("offsite_region", {"backup_region": "europe-west1", "primary_region": "europe-west1"}, "FAIL"),
    ("offsite_region", {"status_code": 403}, "UNKNOWN"),
]


@pytest.mark.parametrize("key,raw,expected", CASES, ids=[f"{k}:{e}" for k, raw, e in CASES])
def test_verdict_example(key, raw, expected):
    assessment, reason = verdict_for(key, raw)
    assert assessment == expected, f"{key} {raw} -> {assessment} ({reason}), expected {expected}"
    assert reason, "every verdict must carry a non-empty reason"


def test_unknown_never_passes_on_any_control():
    """PRD edge-case 4: loss of read access must never look like compliance."""
    for key in (
        "AU-2",
        "AU-11",
        "SC-28(1)",
        "AU-9(3)",
        "sink",
        "CP-9",
        "CP-9:freshness",
        "CP-9(2)",
        "completeness",
        "enrollment",
        "data_access",
        "AU-3",
        "AU-9(4)",
        "AU-5(2)",
        "detection_rule",
        "prevention",
        "backup_retention",
        "CP-9(8)",
        "offsite_region",
    ):
        assessment, _ = verdict_for(key, {"error": "PermissionDenied"})
        assert assessment == "UNKNOWN", f"{key} returned {assessment} on a read error"
