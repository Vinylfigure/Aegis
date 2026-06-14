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


class _Backups:
    def list(self, project, instance):
        return _Resp({"items": []})


class _FakeSql:
    def __init__(self, items):
        self._items = items

    def instances(self):
        return _Instances(self._items)

    def backups(self):
        return _Backups()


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


def test_collect_with_failing_clients_is_unknown(monkeypatch):
    # _clients() raising must yield UNKNOWN records, not propagate
    import aegis.collectors.backup_restore as br

    def boom():
        raise RuntimeError("no ADC")

    monkeypatch.setattr(br, "_clients", boom)
    recs = collect(CFG, "run1")
    assert recs and all(r.assessment in ("UNKNOWN", "PASS", "FAIL", "FINDING") for r in recs)
    assert any(r.assessment == "UNKNOWN" for r in recs)
