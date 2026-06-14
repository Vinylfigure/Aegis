"""Event-driven SCOPED collection: each collector emits ONLY the changed asset's
records, and nothing at all for asset types the OTHER collector owns. Pure gating
tests with fake/None clients (no network).
"""

from aegis.collectors import audit_logging, backup_restore
from aegis.config import Config

CFG = Config(project="p", org_id="o", region="europe-west1", evidence_bucket="b",
             dataset="d", topic="t")

BUCKET = "storage.googleapis.com/Bucket"
SINK = "logging.googleapis.com/LogSink"
PROJECT = "cloudresourcemanager.googleapis.com/Project"
SQLT = "sqladmin.googleapis.com/Instance"
DISKT = "compute.googleapis.com/Disk"

# A non-empty clients dict whose values are never reached for out-of-scope sections
# (so gating is what's exercised; in-scope reads hit None → UNKNOWN, which is fine —
# this test asserts WHICH sections ran, not their assessments).
NONE_CLIENTS = dict.fromkeys(
    ("storage", "crm", "logging_config", "monitoring", "logging_metrics", "iam", "orgpolicy")
)


# --- Collector 1 (audit logging) gating -------------------------------------


def test_audit_skips_non_audit_asset_without_clients():
    # A Cloud SQL change must not run Collector 1 — and must not even build clients.
    assert audit_logging.collect(CFG, "r", scope={"asset_type": SQLT}) == []


def test_audit_bucket_scope_only_bucket_controls():
    recs = audit_logging.collect(CFG, "r", clients=dict(NONE_CLIENTS),
                                 scope={"asset_type": BUCKET})
    assert {r.control_id for r in recs} == {"AU-11", "SC-28(1)", "AU-9(4)", "AU-9(3)"}


def test_audit_sink_scope_only_au6():
    recs = audit_logging.collect(CFG, "r", clients=dict(NONE_CLIENTS),
                                 scope={"asset_type": SINK})
    assert {r.control_id for r in recs} == {"AU-6"}


def test_audit_project_scope_project_controls():
    recs = audit_logging.collect(CFG, "r", clients=dict(NONE_CLIENTS),
                                 scope={"asset_type": PROJECT})
    assert {r.control_id for r in recs} == {"AU-2", "AU-3", "CM-5", "AU-5(2)", "SI-4"}


def test_audit_full_sweep_unchanged_when_no_scope():
    recs = audit_logging.collect(CFG, "r", clients=dict(NONE_CLIENTS), scope=None)
    assert {r.control_id for r in recs} == {
        "AU-2", "AU-3", "AU-6", "AU-11", "SC-28(1)", "AU-9(4)", "AU-9(3)", "CM-5", "AU-5(2)", "SI-4"
    }


# --- Collector 2 (backup & restore) gating + name narrowing -----------------


class _Resp:
    def __init__(self, data):
        self._d = data

    def execute(self):
        return self._d


class _FakeSql:
    def __init__(self, items):
        self._items = items

    def instances(self):
        outer = self

        class _I:
            def list(self, project):
                return _Resp({"items": outer._items})

        return _I()

    def backups(self):
        class _B:
            def list(self, project, instance):
                return _Resp({"items": []})

        return _B()


class _FakeCompute:
    def disks(self):
        class _D:
            def aggregatedList(self, project):
                return _Resp({"items": {}})

        return _D()


def test_backup_skips_non_backup_asset_without_clients():
    assert backup_restore.collect(CFG, "r", scope={"asset_type": BUCKET}) == []


def test_backup_sql_scope_includes_restore_record(tmp_path, monkeypatch):
    monkeypatch.setenv("AEGIS_RESTORE_RECORD", str(tmp_path / "none.json"))
    clients = {"sql": _FakeSql([]), "compute": _FakeCompute()}
    recs = backup_restore.collect(CFG, "r", clients=clients, scope={"asset_type": SQLT})
    assert any(r.control_id == "CP-9(2)" for r in recs)  # restore evidence present


def test_backup_disk_scope_excludes_sql_and_restore():
    clients = {"sql": _FakeSql([]), "compute": _FakeCompute()}
    recs = backup_restore.collect(CFG, "r", clients=clients, scope={"asset_type": DISKT})
    assert all(r.control_id != "CP-9(2)" for r in recs)


def test_collect_sql_name_filter_narrows_to_one_instance():
    from aegis.collectors.backup_restore import _collect_sql

    insts = [
        {"name": "db1", "region": "r", "settings": {"backupConfiguration": {}}},
        {"name": "db2", "region": "r", "settings": {"backupConfiguration": {}}},
    ]
    recs = _collect_sql(CFG, "r", _FakeSql(insts), name_filter="db2")
    assert {r.resource.id for r in recs} == {"db2"}
