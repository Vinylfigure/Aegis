"""Collector 1 mapping tests for the Pass-3.5 coverage additions (fake GCP clients).

Covers: AU-9(4) system-principal tuning (a correctly-restricted central bucket reads
PASS, not a false broad-grant FAIL), AU-9(3) re-performance + lock state, and CM-5
prevention (truthful FAIL when none configured; UNKNOWN when both reads fail).
"""

from types import SimpleNamespace

from aegis.collectors.audit_logging import (
    _aegis_privileged_set,
    _read_bucket,
    _read_evidence_integrity,
    _read_prevention,
)
from aegis.schema import EvidenceRecord, Resource
from aegis.verdict import verdict_for

# --- fakes ------------------------------------------------------------------


class _FakeBlob:
    def __init__(self, name, data=b""):
        self.name = name
        self._data = data

    def download_as_bytes(self):
        return self._data


class _FakeBucket:
    def __init__(self, *, locked=False, retention=0, members=None, iam_error=None):
        self.retention_policy_locked = locked
        self.retention_period = retention
        self.versioning_enabled = True
        self.default_kms_key_name = None
        self._members = members or []
        self._iam_error = iam_error

    def get_iam_policy(self, requested_policy_version=3):
        if self._iam_error:
            raise RuntimeError(self._iam_error)
        return SimpleNamespace(bindings=[{"members": self._members}])


class _FakeStorage:
    def __init__(self, bucket, blobs=None, get_error=None):
        self._bucket, self._blobs, self._get_error = bucket, blobs or [], get_error

    def get_bucket(self, name):
        if self._get_error:
            raise RuntimeError(self._get_error)
        return self._bucket

    def list_blobs(self, name, max_results=None):
        return iter(self._blobs)


class _Resp:
    def __init__(self, data):
        self._d = data

    def execute(self):
        return self._d


# --- AU-9(4): system principals are privileged --------------------------------


def test_central_bucket_au94_pass_au11_fail():
    """365d-but-unlocked central bucket with only platform principals: AU-9(4) PASS
    (no false broad grant), AU-11 FAIL (the honest unlocked baseline)."""
    bucket = _FakeBucket(
        locked=False,
        retention=365 * 24 * 3600,
        members=[
            "projectOwner:aegis-8472",
            "projectViewer:aegis-8472",
            "serviceAccount:service-org-1@gcp-sa-logging.iam.gserviceaccount.com",
        ],
    )
    raw = _read_bucket(_FakeStorage(bucket), "central", _aegis_privileged_set("aegis-8472"))
    assert verdict_for("AU-9(4)", raw)[0] == "PASS"
    assert verdict_for("AU-11", raw)[0] == "FAIL"  # ≥365d but unlocked
    assert verdict_for("SC-28(1)", raw)[0] == "PASS"  # google-managed FIPS


def test_central_bucket_au94_fail_on_human_grant():
    bucket = _FakeBucket(members=["projectOwner:p", "user:intruder@example.com"])
    raw = _read_bucket(_FakeStorage(bucket), "central", _aegis_privileged_set("p"))
    assert verdict_for("AU-9(4)", raw)[0] == "FAIL"


def test_bucket_iam_read_denied_is_unknown():
    bucket = _FakeBucket(iam_error="Forbidden")
    raw = _read_bucket(_FakeStorage(bucket), "central", _aegis_privileged_set("p"))
    assert verdict_for("AU-9(4)", raw)[0] == "UNKNOWN"  # never PASS on lost visibility


# --- AU-9(3): re-performance + lock state -------------------------------------


def _evidence_blob(name="AU-2/p/global/r/h.json"):
    rec = EvidenceRecord(
        run_id="r", control_id="AU-2", framework_refs=["x"],
        resource=Resource("p", "global", "t", "i"), collected_at="2026-01-01T00:00:00Z",
        collector_version="0.1.0", policy_version="v", source_endpoint="ep",
        raw_observation={"a": 1}, assessment="PASS", reason="ok",
    ).stamped()
    return _FakeBlob(name, rec.to_json().encode())


def test_au93_passes_when_hash_matches_and_locked():
    storage = _FakeStorage(_FakeBucket(locked=True), [_evidence_blob()])
    raw = _read_evidence_integrity(storage, "evidence")
    assert raw["recomputed_hash"] == raw["stored_hash"]
    assert verdict_for("AU-9(3)", raw)[0] == "PASS"


def test_au93_fails_when_unlocked():
    storage = _FakeStorage(_FakeBucket(locked=False), [_evidence_blob()])
    raw = _read_evidence_integrity(storage, "evidence")
    assert verdict_for("AU-9(3)", raw)[0] == "FAIL"  # hash ok but bucket not locked


def test_au93_skips_run_level_objects_and_is_unknown_when_none():
    storage = _FakeStorage(_FakeBucket(locked=True), [_FakeBlob("_runs/r/reconciliation.json")])
    raw = _read_evidence_integrity(storage, "evidence")
    assert verdict_for("AU-9(3)", raw)[0] == "UNKNOWN"  # nothing to sample → never PASS


def test_au93_read_error_is_unknown():
    raw = _read_evidence_integrity(_FakeStorage(None, get_error="Boom"), "evidence")
    assert verdict_for("AU-9(3)", raw)[0] == "UNKNOWN"


# --- CM-5: prevention guardrails ---------------------------------------------


class _IamFake:
    def __init__(self, policies=None, boom=False):
        self._p, self._boom = policies or [], boom

    def policies(self):
        return self

    def listPolicies(self, parent):  # noqa: N802 — mirrors IAM v2 method name
        if self._boom:
            raise RuntimeError("403")
        return _Resp({"policies": self._p})


class _OrgFake:
    def __init__(self, policies=None, boom=False):
        self._p, self._boom = policies or [], boom

    def projects(self):
        return self

    def policies(self):
        return self

    def list(self, parent):
        if self._boom:
            raise RuntimeError("403")
        return _Resp({"policies": self._p})


def test_cm5_truthful_fail_when_no_guardrails():
    raw = _read_prevention("p", _IamFake(), _OrgFake())
    assert raw["deny_policy_present"] is False
    assert verdict_for("prevention", raw)[0] == "FAIL"  # honest: none configured


def test_cm5_unknown_when_both_reads_fail():
    raw = _read_prevention("p", _IamFake(boom=True), _OrgFake(boom=True))
    assert verdict_for("prevention", raw)[0] == "UNKNOWN"  # loss of visibility


def test_cm5_present_but_unmonitored_is_fail():
    raw = _read_prevention("p", _IamFake(policies=[{"name": "deny-1"}]), _OrgFake())
    assert raw["deny_policy_present"] is True
    assert verdict_for("prevention", raw)[0] == "FAIL"  # present but break-glass unmonitored
