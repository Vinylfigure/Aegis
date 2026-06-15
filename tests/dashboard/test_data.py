"""Dashboard data-layer — pure shapers + the load-bearing hash re-verification.

No Streamlit, no GCP SDKs: the GCS client is injected as a fake. The negative case
(a body whose raw_observation was mutated post-hash) proves `fetch_and_verify`
ACTUALLY re-performs the SHA-256 rather than trusting the stored value.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from aegis.config import Config
from aegis.dashboard import data
from aegis.evidence.store import object_path
from aegis.schema import EvidenceRecord, Resource

CFG = Config(project="aegis-8472", org_id="o", region="europe-west1",
             evidence_bucket="aegis-evidence-aegis-8472", dataset="aegis_evidence", topic="t")


def _record() -> EvidenceRecord:
    return EvidenceRecord(
        run_id="2026-06-14T03:00:00Z-7f3a",
        control_id="AU-3",
        framework_refs=["FedRAMP-High:AU-3"],
        resource=Resource("aegis-8472", "global", "audit_content_config", "aegis-8472"),
        collected_at="2026-06-14T03:00:11Z",
        collector_version="0.1.0",
        policy_version="2026.06.1",
        source_endpoint="cloudresourcemanager.projects.getIamPolicy",
        raw_observation={"enabled_log_types": ["ADMIN_READ", "DATA_READ", "DATA_WRITE"]},
        assessment="PASS",
        reason="all required event-class log types enabled",
    ).stamped()


# --- pure shaping ------------------------------------------------------------


def test_object_key_matches_store_object_path():
    rec = _record()
    row = {"run_id": rec.run_id, "control_id": rec.control_id, "project": rec.resource.project,
           "region": rec.resource.region, "resource_id": rec.resource.id,
           "record_hash": rec.record_hash, "assessment": rec.assessment}
    assert data.object_key(row) == object_path(rec)


def test_build_grid_flags_stale_and_transition_and_sorts():
    now = datetime(2026, 6, 14, 12, 0, 0, tzinfo=timezone.utc)
    rows = [
        {"control_id": "CP-9(2)", "project": "p", "region": "r", "resource_id": "db1",
         "assessment": "UNKNOWN", "collected_at": "2026-06-14T11:59:00Z", "record_hash": "h"},
        {"control_id": "AU-3", "project": "p", "region": "r", "resource_id": "a",
         "assessment": "PASS", "collected_at": "2026-06-14T00:00:00Z", "record_hash": "h"},
    ]
    prev = {"CP-9(2)|db1": "PASS"}  # was PASS, now UNKNOWN → transitioned
    grid = data.build_grid(rows, now=now, prev_state=prev)
    assert [t["control_id"] for t in grid] == ["AU-3", "CP-9(2)"]  # sorted
    au3, cp9 = grid
    assert au3["stale"] is True  # 12h old > 2h window
    assert cp9["transitioned"] is True and cp9["assessment"] == "UNKNOWN"
    assert au3["transitioned"] is False  # PASS never alerts


def test_open_exceptions_counts_non_pass():
    rows = [{"assessment": a} for a in ("PASS", "FAIL", "UNKNOWN", "FINDING", "PASS")]
    assert data.open_exceptions(rows) == 3


def test_partition_osi_splits_entity_vs_inherited():
    rows = [
        {"control_id": "AU-3", "resource_id": "a"},
        {"control_id": "SC-28(1)", "resource_id": "b"},  # inherited-from-GCP
    ]
    split = data.partition_osi(rows)
    assert split["AU-3"]["entity"] and not split["AU-3"]["inherited"]
    assert split["SC-28(1)"]["inherited"] and not split["SC-28(1)"]["entity"]


# --- fetch_and_verify with an injected fake storage client -------------------


class _FakeBlob:
    def __init__(self, text, generation=1):
        self._text = text
        self.generation = generation

    def download_as_text(self):
        return self._text


class _FakeBucket:
    def __init__(self, text):
        self._text = text

    def blob(self, key):
        return _FakeBlob(self._text)


class _FakeStorage:
    def __init__(self, text):
        self._text = text

    def bucket(self, name):
        return _FakeBucket(self._text)


def test_fetch_and_verify_passes_on_intact_object():
    rec = _record()
    fake = _FakeStorage(rec.to_json())
    res = data.fetch_and_verify(CFG, "k", client=fake)
    assert res["hash_ok"] is True
    assert res["stored_hash"] == res["recomputed_hash"] == rec.record_hash
    assert res["record"].assessment == "PASS"
    assert res["error"] is None


def test_fetch_and_verify_detects_tamper():
    """A body mutated AFTER hashing must fail re-verification (verdict suppressed)."""
    rec = _record()
    parsed = json.loads(rec.to_json())
    parsed["raw_observation"] = {"enabled_log_types": []}  # tamper, hash NOT recomputed
    fake = _FakeStorage(json.dumps(parsed))
    res = data.fetch_and_verify(CFG, "k", client=fake)
    assert res["hash_ok"] is False
    assert res["stored_hash"] != res["recomputed_hash"]


def test_fetch_and_verify_read_error_is_loss_of_visibility():
    class _Boom:
        def bucket(self, name):
            raise RuntimeError("denied")

    res = data.fetch_and_verify(CFG, "k", client=_Boom())
    assert res["hash_ok"] is False and res["record"] is None and res["error"]


# --- new executive pure helpers ----------------------------------------------


def test_kpi_summary_counts_and_pct():
    rows = [{"assessment": a} for a in ("PASS", "PASS", "FAIL", "UNKNOWN")]
    k = data.kpi_summary(rows)
    assert k["counts"] == {"PASS": 2, "FAIL": 1, "UNKNOWN": 1, "FINDING": 0}
    assert k["total"] == 4 and k["compliance_pct"] == 50


def test_group_controls_by_domain_uses_catalog():
    g = data.group_controls_by_domain(["AU-2", "CP-9", "AU-11", "CP-6"])
    from aegis.dashboard import catalog
    assert set(g[catalog.DOMAIN_AUDIT]) == {"AU-2", "AU-11"}
    assert set(g[catalog.DOMAIN_BACKUP]) == {"CP-9", "CP-6"}


def test_filter_by_framework():
    ids = ["AU-2", "SC-28(1)", "CP-9"]  # SC-28(1) has no SOC2 ref
    assert set(data.filter_by_framework(ids, "FedRAMP-High")) == {"AU-2", "SC-28(1)", "CP-9"}
    assert "SC-28(1)" not in data.filter_by_framework(ids, "SOC 2")


def test_coverage_matrix():
    rows = [
        {"project": "p1", "region": "global"}, {"project": "p1", "region": "global"},
        {"project": "p2", "region": "europe-west1"},
    ]
    cm = data.coverage_matrix(rows)
    assert cm["projects"] == ["p1", "p2"]
    assert cm["cells"][("p1", "global")] == 2 and cm["cells"][("p2", "europe-west1")] == 1


def test_sample_sql_text_includes_filters_and_limit():
    sql = data.sample_sql_text(CFG, control_id="AU-2", start="2026-06-01T00:00:00Z",
                               end="2026-06-14T23:59:59Z", limit=25, order="random")
    assert "control_id = 'AU-2'" in sql
    assert "collected_at >= '2026-06-01T00:00:00Z'" in sql
    assert "ORDER BY RAND()" in sql and "LIMIT 25" in sql


def test_bq_console_link_encodes_sql_and_project():
    link = data.bq_console_link("aegis-8472", "SELECT * FROM `t` WHERE x = 'y'")
    assert link.startswith("https://console.cloud.google.com/bigquery?project=aegis-8472")
    assert "SELECT%20%2A%20FROM" in link  # url-encoded
    assert "ws=!1m0" not in link  # the empty-workspace token suppressed the prefilled SQL


def test_logs_explorer_link():
    log_filter = 'logName="projects/aegis-8472/logs/cloudaudit.googleapis.com%2Factivity"'
    link = data.logs_explorer_link("aegis-8472", log_filter)
    assert link.startswith("https://console.cloud.google.com/logs/query;query=")
    assert link.endswith("?project=aegis-8472")
    assert "logName%3D" in link  # url-encoded filter
    # The filter's path slashes must be encoded, not left literal — unencoded slashes in
    # the ;query= matrix segment make the console SPA router 404 ("URL not found").
    query_part = link.split(";query=", 1)[1].split("?project=", 1)[0]
    assert "/" not in query_part
    assert "%2F" in query_part  # real path slashes
    assert "%252F" in query_part  # the literal %2F in the logName, double-encoded


def test_audit_events_parses_principal_method_timestamp():
    class _Entry:
        def __init__(self, rep):
            self._rep = rep

        def to_api_repr(self):
            return self._rep

    class _FakeLogging:
        def list_entries(self, **kw):
            return [_Entry({
                "protoPayload": {"authenticationInfo": {"principalEmail": "ops@acme.com"},
                                 "methodName": "cloudsql.instances.update"},
                "timestamp": "2026-06-14T22:00:00Z"})]

    res = data.audit_events(CFG, project="p", region="r", resource_id="db1",
                            resource_type="sqladmin.Instance", client=_FakeLogging())
    assert res["error"] is None
    assert res["events"][0] == {"principal": "ops@acme.com",
                                "method": "cloudsql.instances.update",
                                "timestamp": "2026-06-14T22:00:00Z"}
    assert "cloudaudit" in res["filter"]


def test_is_stale():
    now = datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
    assert data.is_stale("2026-06-14T00:00:00Z", now) is True       # ~36h old
    assert data.is_stale("2026-06-15T10:00:00Z", now) is False      # 2h old
    assert data.is_stale("garbage", now) is False                   # unparseable → not hidden


def test_config_diff_shows_changed_fields_only():
    diff = data.config_diff(
        {"retained_copies": 3, "online": 1, "schedule": "daily"},
        {"retained_copies": 0, "online": 0, "schedule": "daily"})
    d = {label: (old, new) for label, old, new in diff}
    assert d["Retained copies"] == ("3", "0")
    assert d["Online copies"] == ("1", "0")
    assert "Schedule" not in d  # unchanged field omitted


def test_config_diff_skips_internal_and_handles_missing_prior():
    assert data.config_diff({}, {"retained_copies": 0}) == [("Retained copies", "—", "0")]
    assert data.config_diff({"error": "x"}, {"error": "y"}) == []  # internal keys skipped


def test_sample_sql_text_includes_resource_type_and_status():
    sql = data.sample_sql_text(CFG, resource_type="sqladmin.Instance", assessment="FAIL", limit=5)
    assert "resource_type = 'sqladmin.Instance'" in sql
    assert "assessment = 'FAIL'" in sql
    assert "resource_type, resource_id" in sql  # selected column present


def test_project_display_resolves_and_degrades():
    class _Proj:
        def get(self, projectId):
            class _Req:
                def execute(_self):
                    return {"name": "Aegis Host", "projectId": "aegis-8472"}
            return _Req()

    class _Client:
        def projects(self):
            return _Proj()

    assert data.project_display("aegis-8472", client=_Client()) == "Aegis Host (aegis-8472)"

    class _Boom:
        def projects(self):
            raise RuntimeError("denied")

    assert data.project_display("159062685976", client=_Boom()) == "159062685976"


def test_audit_events_degrades_on_error():
    class _Boom:
        def list_entries(self, **kw):
            raise RuntimeError("denied")

    res = data.audit_events(CFG, project="p", region="r", resource_id="db1",
                            resource_type="sqladmin.Instance", client=_Boom())
    assert res["events"] == [] and res["error"]
