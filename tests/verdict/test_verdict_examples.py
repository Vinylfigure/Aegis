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
    ("CP-9:freshness", {"last_backup_age_h": 30, "rpo_h": 24, "pitr": False}, "FAIL"),
    (
        "CP-9:freshness",
        {"last_backup_age_h": 30, "rpo_h": 24, "pitr": True, "binlog_current": True},
        "PASS",
    ),
    (
        "CP-9(2)",
        {"restore": "success", "row_count_match": True, "elapsed_within_sla": True},
        "PASS",
    ),
    ("completeness", {"cai": 42, "list_api": 41}, "FAIL"),
    ("enrollment", {"type": "sqladmin.Instance", "backup_config": "none"}, "FINDING"),
]


@pytest.mark.parametrize("key,raw,expected", CASES, ids=[f"{k}:{e}" for k, raw, e in CASES])
def test_verdict_example(key, raw, expected):
    assessment, reason = verdict_for(key, raw)
    assert assessment == expected, f"{key} {raw} -> {assessment} ({reason}), expected {expected}"
    assert reason, "every verdict must carry a non-empty reason"


def test_unknown_never_passes_on_any_control():
    """PRD edge-case 4: loss of read access must never look like compliance."""
    for key in ("AU-2", "AU-11", "SC-28(1)", "AU-9(3)", "sink", "CP-9", "completeness"):
        assessment, _ = verdict_for(key, {"error": "PermissionDenied"})
        assert assessment == "UNKNOWN", f"{key} returned {assessment} on a read error"
