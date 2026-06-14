"""Collector 2 mapping tests (fake GCP clients; no network).

Guards the loss-of-visibility contract at the COLLECTOR layer: a missing restore
record, a backups.list API error, and a per-instance processing error must all
become UNKNOWN records — never a synthesized PASS.
"""

from aegis.collectors.backup_restore import _collect_sql, _restore_record, collect
from aegis.config import Config

CFG = Config(project="p", org_id="o", region="europe-west1", evidence_bucket="b",
             dataset="d", topic="t")


# --- restore record (CP-9(2)) ----------------------------------------------


def test_missing_restore_record_is_unknown(tmp_path, monkeypatch):
    monkeypatch.setenv("AEGIS_RESTORE_RECORD", str(tmp_path / "does-not-exist.json"))
    recs = _restore_record(CFG, "run1", None)
    assert len(recs) == 1
    assert recs[0].control_id == "CP-9(2)"
    assert recs[0].assessment == "UNKNOWN"  # never PASS without evidence


def test_valid_restore_record_passes():
    rr = {"restore": "success", "row_count_match": True, "elapsed_within_sla": True,
          "src_instance": "i"}
    recs = _restore_record(CFG, "run1", rr)
    assert recs[0].assessment == "PASS"


# --- Cloud SQL fakes --------------------------------------------------------


class _Resp:
    def __init__(self, data):
        self._d = data

    def execute(self):
        return self._d


class _Instances:
    def __init__(self, items):
        self._items = items

    def list(self, project):
        return _Resp({"items": self._items})


class _BackupRuns:
    def __init__(self, items=None):
        self._items = items or []

    def list(self, project, instance):
        return _Resp({"items": self._items})


class _FakeSql:
    def __init__(self, items, backup_runs=None):
        self._items = items
        self._runs = backup_runs

    def instances(self):
        return _Instances(self._items)

    def backupRuns(self):  # noqa: N802 — mirrors the sqladmin v1beta4 collection name
        return _BackupRuns(self._runs)


def test_compliant_sql_instance_enrolls_pass():
    inst = {"name": "db", "region": "europe-west1",
            "settings": {"backupConfiguration": {
                "enabled": True, "pointInTimeRecoveryEnabled": True,
                "backupRetentionSettings": {"retainedBackups": 7}}}}
    recs = _collect_sql(CFG, "run1", _FakeSql([inst]))
    enroll = [r for r in recs if r.raw_observation.get("type") == "sqladmin.Instance"][0]
    assert enroll.assessment == "PASS"
    retention = [r for r in recs if "retained_backups" in r.raw_observation][0]
    assert retention.assessment == "PASS"  # 7 >= 3


def test_sql_instance_processing_error_is_unknown():
    # settings=None makes `.get("backupConfiguration")` raise → per-instance UNKNOWN
    bad = {"name": "db", "region": "r", "settings": None}
    recs = _collect_sql(CFG, "run1", _FakeSql([bad]))
    assert any(r.assessment == "UNKNOWN" for r in recs)


def test_sql_freshness_uses_backup_runs_not_attribute_error():
    # Regression: sql.backups().list raised AttributeError on the deployed job.
    # With a recent successful backupRun, freshness must read PASS (within RPO), not UNKNOWN.
    from datetime import datetime, timezone

    recent = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    inst = {"name": "db", "region": "europe-west1",
            "settings": {"backupConfiguration": {
                "enabled": True, "pointInTimeRecoveryEnabled": False,
                "backupRetentionSettings": {"retainedBackups": 7}}}}
    runs = [{"status": "SUCCESSFUL", "endTime": recent}]
    recs = _collect_sql(CFG, "run1", _FakeSql([inst], backup_runs=runs))
    fresh = [r for r in recs if r.source_endpoint == "sqladmin.backups.list"][0]
    assert fresh.assessment == "PASS", fresh.raw_observation


# --- Compute disk fakes -----------------------------------------------------


class _Disks:
    def __init__(self, agg):
        self._agg = agg

    def aggregatedList(self, project):  # noqa: N802 — mirrors compute API name
        return _Resp({"items": self._agg})


class _ResourcePolicies:
    def __init__(self, policy):
        self._policy = policy

    def get(self, project, region, resourcePolicy):  # noqa: N803 — API kw name
        return _Resp(self._policy)


class _Snapshots:
    def __init__(self, items):
        self._items = items

    def list(self, project):
        return _Resp({"items": self._items})


class _FakeCompute:
    def __init__(self, agg, policy=None, snapshots=None):
        self._agg, self._policy, self._snaps = agg, policy, snapshots or []

    def disks(self):
        return _Disks(self._agg)

    def resourcePolicies(self):  # noqa: N802 — mirrors compute API name
        return _ResourcePolicies(self._policy)

    def snapshots(self):
        return _Snapshots(self._snaps)


_POLICY_URL = (
    "https://www.googleapis.com/compute/v1/projects/p/regions/europe-west1/"
    "resourcePolicies/aegis-snap-sched"
)


def test_scheduled_disk_resolves_policy_to_cp9_pass():
    from datetime import datetime, timezone

    from aegis.collectors.backup_restore import _collect_disks

    agg = {"zones/europe-west1-b": {"disks": [
        {"name": "aegis-disk-demo", "zone": "zones/europe-west1-b",
         "resourcePolicies": [_POLICY_URL]}]}}
    policy = {"snapshotSchedulePolicy": {
        "retentionPolicy": {"maxRetentionDays": 7},
        "schedule": {"dailySchedule": {"daysInCycle": 1}}}}
    fresh_ts = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    snaps = [{"sourceDisk": ".../disks/aegis-disk-demo", "creationTimestamp": fresh_ts,
              "status": "READY"}]
    recs = _collect_disks(CFG, "run1", _FakeCompute(agg, policy, snaps))

    cp9 = [r for r in recs if r.source_endpoint == "compute.resourcePolicies.get"][0]
    assert cp9.assessment == "PASS"  # 7 copies >= 3, online, daily
    assert cp9.raw_observation["retained_copies"] == 7
    freshness = [r for r in recs if r.source_endpoint == "compute.snapshots.list"][0]
    assert freshness.assessment == "PASS"  # snapshot age within RPO


def test_unscheduled_disk_is_finding_and_cp9_fail():
    from aegis.collectors.backup_restore import _collect_disks

    agg = {"zones/europe-west1-b": {"disks": [
        {"name": "naked-disk", "zone": "zones/europe-west1-b"}]}}
    recs = _collect_disks(CFG, "run1", _FakeCompute(agg))
    enroll = [r for r in recs if r.raw_observation.get("type") == "compute.Disk"][0]
    assert enroll.assessment == "FINDING"  # backup-eligible, no schedule
    cp9 = [r for r in recs if r.source_endpoint == "compute.resourcePolicies.get"][0]
    assert cp9.assessment == "FAIL"


def test_unreadable_snapshot_policy_is_unknown():
    from aegis.collectors.backup_restore import _collect_disks

    class _BoomPolicies:
        def get(self, project, region, resourcePolicy):  # noqa: N803
            raise RuntimeError("403")

    class _Compute(_FakeCompute):
        def resourcePolicies(self):  # noqa: N802
            return _BoomPolicies()

    agg = {"zones/europe-west1-b": {"disks": [
        {"name": "d", "zone": "zones/europe-west1-b", "resourcePolicies": [_POLICY_URL]}]}}
    recs = _collect_disks(CFG, "run1", _Compute(agg))
    cp9 = [r for r in recs if r.source_endpoint == "compute.resourcePolicies.get"][0]
    assert cp9.assessment == "UNKNOWN"  # loss of visibility on copy count → never PASS


def test_disk_encryption_cp9_8_google_managed_pass():
    # Compute parity: every disk emits a CP-9(8) encryption record (snapshots inherit
    # disk encryption). Google-managed FIPS key → PASS.
    from aegis.collectors.backup_restore import _collect_disks

    agg = {"zones/europe-west1-b": {"disks": [
        {"name": "naked-disk", "zone": "zones/europe-west1-b"}]}}
    recs = _collect_disks(CFG, "run1", _FakeCompute(agg))
    enc = [r for r in recs if r.control_id == "CP-9(8)"]
    assert len(enc) == 1
    assert enc[0].assessment == "PASS"
    assert enc[0].raw_observation["kms"] == "google-managed"


def test_disk_encryption_cp9_8_cmek_pass():
    from aegis.collectors.backup_restore import _collect_disks

    agg = {"zones/europe-west1-b": {"disks": [
        {"name": "cmek-disk", "zone": "zones/europe-west1-b",
         "diskEncryptionKey": {"kmsKeyName": "projects/p/locations/eu/keyRings/k/cryptoKeys/c"}}]}}
    recs = _collect_disks(CFG, "run1", _FakeCompute(agg))
    enc = [r for r in recs if r.control_id == "CP-9(8)"][0]
    assert enc.assessment == "PASS"
    assert enc.raw_observation["kms"] == "customer-managed"


def test_restore_record_from_gcs(monkeypatch):
    # Default source is gs://<bucket>/_restore/latest.json; loader maps a download to PASS.
    import aegis.collectors.backup_restore as br

    monkeypatch.delenv("AEGIS_RESTORE_RECORD", raising=False)
    payload = {"restore": "success", "row_count_match": True, "elapsed_within_sla": True,
               "src_instance": "aegis-sql-demo"}
    seen = {}

    def fake_load(src):
        seen["src"] = src
        return payload

    monkeypatch.setattr(br, "_load_restore_record", fake_load)
    recs = br._restore_record(CFG, "run1", None)
    assert seen["src"] == "gs://b/_restore/latest.json"
    assert recs[0].assessment == "PASS"


def test_collect_with_failing_clients_is_unknown(monkeypatch):
    # _clients() raising must yield UNKNOWN records, not propagate
    import aegis.collectors.backup_restore as br

    def boom():
        raise RuntimeError("no ADC")

    monkeypatch.setattr(br, "_clients", boom)
    recs = collect(CFG, "run1")
    assert recs and all(r.assessment in ("UNKNOWN", "PASS", "FAIL", "FINDING") for r in recs)
    assert any(r.assessment == "UNKNOWN" for r in recs)
