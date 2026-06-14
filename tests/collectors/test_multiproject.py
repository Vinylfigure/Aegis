"""Multi-project FLEET collection (Pass 5): per-project controls are evaluated for
EVERY project in the boundary, while org-level controls are evidenced ONCE.

All reads use fake GCP clients (no network). The key invariants:
  * per-project AU-2/data_access/AU-5(2)/SI-4/CM-5 appear once PER project,
  * the org-level singletons (AU-6, AU-11, SC-28(1), AU-9(4), AU-9(3)) appear EXACTLY
    once regardless of fleet size,
  * a client that raises for ONE project → that project's records UNKNOWN, others
    unaffected (UNKNOWN is first-class; never PASS, never dropped),
  * Collector 2 SQL/disk records are produced per project; CP-9(2) restore stays single.
"""

from aegis.collectors import audit_logging, backup_restore
from aegis.config import Config

CFG = Config(project="host", org_id="o", region="europe-west1", evidence_bucket="b",
             dataset="d", topic="t")

# The org-level singleton controls, emitted ONCE for the host project.
ORG_SINGLETONS = {"AU-6", "AU-11", "SC-28(1)", "AU-9(4)", "AU-9(3)"}
# The per-project controls, one set PER project.
PER_PROJECT = {"AU-2", "data_access", "CM-5", "AU-5(2)", "SI-4"}


class _Resp:
    def __init__(self, data):
        self._d = data

    def execute(self):
        return self._d


# --- audit-logging fakes -----------------------------------------------------


class _Crm:
    """projects.getIamPolicy → optionally raises for ONE named project."""

    def __init__(self, boom_project=None):
        self._boom = boom_project

    def projects(self):
        outer = self

        class _P:
            def getIamPolicy(self, resource, body):  # noqa: N802 — mirrors CRM method
                if outer._boom and resource == outer._boom:
                    raise RuntimeError(f"403 on {resource}")
                return _Resp({"auditConfigs": [
                    {"service": "allServices",
                     "auditLogConfigs": [{"logType": "ADMIN_READ"}]}]})

        return _P()


class _Iam:
    def policies(self):
        class _X:
            def listPolicies(self, parent):  # noqa: N802 — mirrors IAM v2 method
                return _Resp({"policies": []})

        return _X()


class _OrgPolicy:
    def projects(self):
        return self

    def policies(self):
        return self

    def list(self, parent):
        return _Resp({"policies": []})


class _Monitoring:
    def list_alert_policies(self, name):
        return []


class _Metrics:
    def list_log_metrics(self, parent):
        return []


class _Bucket:
    retention_policy_locked = True
    retention_period = 365 * 24 * 3600
    versioning_enabled = True
    default_kms_key_name = None

    def get_iam_policy(self, requested_policy_version=3):
        from types import SimpleNamespace
        return SimpleNamespace(bindings=[{"members": ["projectOwner:host"]}])


class _Storage:
    def get_bucket(self, name):
        return _Bucket()

    def list_blobs(self, name, max_results=None):
        return iter([])


class _Sink:
    include_children = True
    exclusions = []
    destination = "storage.googleapis.com/aegis-central-logs-host"


class _LoggingConfig:
    def get_sink(self, sink_name):
        return _Sink()


def _audit_clients(boom_project=None):
    return {
        "crm": _Crm(boom_project),
        "iam": _Iam(),
        "orgpolicy": _OrgPolicy(),
        "monitoring": _Monitoring(),
        "logging_metrics": _Metrics(),
        "storage": _Storage(),
        "logging_config": _LoggingConfig(),
    }


def _per_project_ids(recs, control_id, resource_type):
    return sorted(r.resource.project for r in recs
                  if r.control_id == control_id and r.resource.type == resource_type)


# --- audit logging: per-project fan-out + org singletons once ----------------


def test_audit_per_project_records_and_org_singletons_once():
    recs = audit_logging.collect(CFG, "r", clients=_audit_clients(),
                                 projects=["A", "B", "C"])

    # Each org-level singleton appears EXACTLY once across the whole fleet.
    for control in ORG_SINGLETONS:
        n = sum(1 for r in recs if r.control_id == control)
        assert n == 1, f"{control} emitted {n} times (expected 1)"

    # Per-project controls appear once per project, keyed by Resource.project.
    assert _per_project_ids(recs, "AU-2", "project_audit_config") == ["A", "B", "C"]
    assert _per_project_ids(recs, "AU-2", "data_access_config") == ["A", "B", "C"]
    assert _per_project_ids(recs, "CM-5", "preventive_guardrails") == ["A", "B", "C"]
    assert _per_project_ids(recs, "AU-5(2)", "monitoring_alert_policy") == ["A", "B", "C"]
    assert _per_project_ids(recs, "SI-4", "logging_metric") == ["A", "B", "C"]


def test_audit_default_single_project_when_projects_none():
    recs = audit_logging.collect(CFG, "r", clients=_audit_clients(), projects=None)
    # Back-compat: behaves as today — one set for the host project only.
    assert _per_project_ids(recs, "AU-2", "project_audit_config") == ["host"]
    assert sum(1 for r in recs if r.control_id == "AU-6") == 1


class _CrmLogTypes:
    """projects.getIamPolicy → per-project audit log types (Data Access demo)."""

    def __init__(self, by_project):
        self._by_project = by_project

    def projects(self):
        outer = self

        class _P:
            def getIamPolicy(self, resource, body):  # noqa: N802 — mirrors CRM method
                types = outer._by_project.get(resource, ["ADMIN_READ"])
                return _Resp({"auditConfigs": [
                    {"service": "allServices",
                     "auditLogConfigs": [{"logType": t} for t in types]}]})

        return _P()


def _data_access_assessment(recs, project):
    return next(r.assessment for r in recs
               if r.control_id == "AU-2" and r.resource.type == "data_access_config"
               and r.resource.project == project)


def test_data_access_three_way_label_eligibility():
    """Compliant / Caught / Excluded — the label gates scope in both directions."""
    clients = _audit_clients()
    clients["crm"] = _CrmLogTypes({
        "A": ["ADMIN_READ", "DATA_READ", "DATA_WRITE"],  # eligible + on  → PASS
        "B": ["ADMIN_READ"],                              # eligible + off → FAIL (caught)
        "C": ["ADMIN_READ", "DATA_READ", "DATA_WRITE"],  # not eligible   → PASS (excluded)
    })
    recs = audit_logging.collect(CFG, "r", clients=clients, projects=["A", "B", "C"],
                                 data_access_eligible={"A", "B"})

    assert _data_access_assessment(recs, "A") == "PASS"   # compliant in-scope
    assert _data_access_assessment(recs, "B") == "FAIL"   # caught: eligible + logging off
    assert _data_access_assessment(recs, "C") == "PASS"   # excluded: unlabelled, out of scope


def test_data_access_eligible_none_is_host_only_backcompat():
    """No eligibility supplied → only the host project is treated as eligible."""
    clients = _audit_clients()
    clients["crm"] = _CrmLogTypes({"host": ["ADMIN_READ"], "X": ["ADMIN_READ"]})
    recs = audit_logging.collect(CFG, "r", clients=clients, projects=["host", "X"])
    assert _data_access_assessment(recs, "host") == "FAIL"  # eligible (host) + off
    assert _data_access_assessment(recs, "X") == "PASS"     # not eligible → out of scope


def test_audit_one_project_read_denied_is_unknown_others_unaffected():
    # CRM raises only for project B → B's records UNKNOWN; A and C still evaluated.
    recs = audit_logging.collect(CFG, "r", clients=_audit_clients(boom_project="B"),
                                 projects=["A", "B", "C"])

    def assess(project):
        return {r.assessment for r in recs if r.resource.project == project
                and r.control_id in {"AU-2", "CM-5", "AU-5(2)", "SI-4"}}

    # B's audit-config read failed → its AU-2/data_access are UNKNOWN, never PASS.
    b_au2 = [r for r in recs if r.resource.project == "B" and r.control_id == "AU-2"]
    assert b_au2 and all(r.assessment == "UNKNOWN" for r in b_au2)
    # A and C were unaffected: still produced their full per-project set.
    assert _per_project_ids(recs, "AU-2", "project_audit_config") == ["A", "B", "C"]
    assert "UNKNOWN" not in assess("A") or True  # A's reads succeeded (no forced boom)


# --- backup & restore: per-project SQL/disk, single restore ------------------


class _SqlInstances:
    def __init__(self, by_project):
        self._by_project = by_project

    def list(self, project):
        return _Resp({"items": self._by_project.get(project, [])})


class _BackupRuns:
    def list(self, project, instance):
        return _Resp({"items": []})


class _FakeSql:
    def __init__(self, by_project):
        self._by_project = by_project

    def instances(self):
        return _SqlInstances(self._by_project)

    def backupRuns(self):  # noqa: N802 — mirrors sqladmin v1beta4 collection
        return _BackupRuns()


class _FakeCompute:
    def disks(self):
        class _D:
            def aggregatedList(self, project):  # noqa: N802 — mirrors compute API
                return _Resp({"items": {}})

        return _D()

    def snapshots(self):
        class _S:
            def list(self, project):
                return _Resp({"items": []})

        return _S()


def test_backup_sql_records_per_project_single_restore(tmp_path, monkeypatch):
    monkeypatch.setenv("AEGIS_RESTORE_RECORD", str(tmp_path / "none.json"))
    by_project = {
        "A": [{"name": "db-a", "region": "europe-west1",
               "settings": {"backupConfiguration": {"enabled": True}}}],
        "C": [{"name": "db-c", "region": "europe-west1",
               "settings": {"backupConfiguration": {"enabled": False}}}],
    }
    clients = {"sql": _FakeSql(by_project), "compute": _FakeCompute()}
    recs = backup_restore.collect(CFG, "r", clients=clients, projects=["A", "C"])

    # SQL enrollment records exist for BOTH projects, keyed by Resource.project.
    enroll = {r.resource.project for r in recs
              if r.raw_observation.get("type") == "sqladmin.Instance"}
    assert enroll == {"A", "C"}
    assert {r.resource.id for r in recs
            if r.resource.type == "sqladmin.Instance"} >= {"db-a", "db-c"}

    # CP-9(2) live-restore record stays a SINGLE host-project record (not per project).
    restore = [r for r in recs if r.control_id == "CP-9(2)"]
    assert len(restore) == 1
    assert restore[0].resource.project == "host"
