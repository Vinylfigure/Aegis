"""Transition-detection tests (PRD §8 — alert on transitions, not levels).

`alerting` must import without the google-cloud SDKs (lazy publisher import);
the Pub/Sub publisher is injected as a mock.
"""

import json
from unittest.mock import MagicMock

from aegis import alerting
from aegis.alerting import (
    alert_transitions,
    bq_evidence_url,
    build_chat_card,
    compute_transitions,
    logs_explorer_url,
)


def test_new_fail_alerts_high():
    out = compute_transitions({}, {"AU-11:p1": "FAIL"})
    assert out == [{"key": "AU-11:p1", "from": "ABSENT", "to": "FAIL", "severity": "high"}]


def test_fail_to_unknown_alerts_high():
    out = compute_transitions({"k": "FAIL"}, {"k": "UNKNOWN"})
    assert out == [{"key": "k", "from": "FAIL", "to": "UNKNOWN", "severity": "high"}]


def test_pass_to_pass_no_alert():
    assert compute_transitions({"k": "PASS"}, {"k": "PASS"}) == []


def test_steady_fail_no_alert():
    # Unchanged FAIL is steady-state — the dashboard shows it, no re-alert.
    assert compute_transitions({"k": "FAIL"}, {"k": "FAIL"}) == []


def test_scoped_run_only_touches_curr_keys():
    """Scoped-run safety: a scoped `curr` (one resource) must NOT alert on the many
    OTHER keys present only in `prev`. compute_transitions iterates `curr` keys only,
    so unrelated prior keys are never read as disappeared/recovered."""
    prev = {"AU-6|sinkA": "PASS", "CP-9|db1": "PASS", "AU-11|bucketX": "PASS"}
    curr = {"AU-6|sinkA": "FAIL"}  # only the changed resource was re-collected
    out = compute_transitions(prev, curr)
    assert out == [{"key": "AU-6|sinkA", "from": "PASS", "to": "FAIL", "severity": "high"}]


def test_new_pass_no_alert():
    assert compute_transitions({}, {"k": "PASS"}) == []


def test_recovery_fail_to_pass_no_alert():
    assert compute_transitions({"k": "FAIL"}, {"k": "PASS"}) == []


def test_pass_to_fail_alerts():
    out = compute_transitions({"k": "PASS"}, {"k": "FAIL"})
    assert out == [{"key": "k", "from": "PASS", "to": "FAIL", "severity": "high"}]


def test_transitions_sorted_by_key():
    out = compute_transitions({}, {"z": "FAIL", "a": "UNKNOWN"})
    assert [t["key"] for t in out] == ["a", "z"]


def test_alert_transitions_noop_when_empty():
    publisher = MagicMock()
    alert_transitions("projects/x/topics/aegis-runs", "run-1", [], publisher=publisher)
    publisher.publish.assert_not_called()


def test_alert_transitions_publishes_digest():
    publisher = MagicMock()
    transitions = [{"key": "k", "from": "PASS", "to": "FAIL", "severity": "high"}]
    alert_transitions(
        "projects/x/topics/aegis-runs", "run-1", transitions, publisher=publisher
    )
    publisher.publish.assert_called_once()
    args, kwargs = publisher.publish.call_args
    assert args[0] == "projects/x/topics/aegis-runs"
    assert b"run-1" in args[1]  # payload carries the run id
    assert kwargs["run_id"] == "run-1"


def test_alerting_module_imports_without_gcp_sdks():
    assert hasattr(alerting, "compute_transitions")


# --- FINDING is alert-worthy (unenrolled backup-eligible resource) -----------


def test_new_finding_alerts_medium():
    out = compute_transitions({}, {"CP-9|disk|d1": "FINDING"})
    assert out == [
        {"key": "CP-9|disk|d1", "from": "ABSENT", "to": "FINDING", "severity": "medium"}
    ]


def test_pass_to_finding_alerts():
    out = compute_transitions({"k": "PASS"}, {"k": "FINDING"})
    assert out[0]["to"] == "FINDING" and out[0]["severity"] == "medium"


def test_steady_finding_no_alert():
    assert compute_transitions({"k": "FINDING"}, {"k": "FINDING"}) == []


# --- deep links (pure) -------------------------------------------------------


def test_logs_explorer_url_strips_gs_scheme_and_targets_project():
    url = logs_explorer_url("aegis-8472", "gs://aegis-central-logs-aegis-8472")
    assert url.startswith("https://console.cloud.google.com/logs/query;query=")
    assert url.endswith("?project=aegis-8472")
    assert "gs%3A%2F%2F" not in url  # scheme stripped before encoding
    # filter slashes fully encoded so the console SPA router doesn't 404
    query_part = url.split(";query=", 1)[1].split("?project=", 1)[0]
    assert "/" not in query_part
    assert "%2F" in query_part


def test_bq_evidence_url_includes_control_and_resource():
    url = bq_evidence_url("aegis-8472", "aegis_evidence", "CP-9", "aegis-sql-demo")
    assert url.startswith("https://console.cloud.google.com/bigquery?project=aegis-8472")
    assert "CP-9" in url and "aegis-sql-demo" in url
    assert "ws=!1m0" not in url


# --- cardsV2 builder (pure) --------------------------------------------------


def _ctx():
    return {"project": "aegis-8472", "dataset": "aegis_evidence"}


def test_build_chat_card_renders_who_when_control_and_links():
    transitions = [{"key": "CP-9|sql|aegis-sql-demo", "from": "PASS", "to": "FAIL",
                    "severity": "high"}]
    records = {"CP-9|sql|aegis-sql-demo": {
        "control_id": "CP-9", "project": "aegis-8472", "region": "europe-west1",
        "resource_type": "sql", "resource_id": "aegis-sql-demo",
        "reason": "backups disabled", "collected_at": "2026-06-15T01:49:01Z"}}
    actors = {"CP-9|sql|aegis-sql-demo": {
        "principalEmail": "demo-operator@example.com", "methodName": "cloudsql.instances.update",
        "timestamp": "2026-06-15T01:48:00Z"}}

    body = build_chat_card("run-9", transitions, records, actors, _ctx())
    blob = json.dumps(body)

    assert body["thread"]["threadKey"] == "run-9"
    assert "CP-9" in blob and "aegis-sql-demo" in blob
    assert "demo-operator@example.com" in blob                    # who
    assert "cloudsql.instances.update" in blob            # method
    assert "backups disabled" in blob                     # reason
    assert "console.cloud.google.com/logs/query" in blob  # logs link
    assert "console.cloud.google.com/bigquery" in blob    # bq link


def test_build_chat_card_without_actor_still_renders():
    transitions = [{"key": "AU-3|audit_content_config|aegis-8472", "from": "PASS",
                    "to": "FAIL", "severity": "high"}]
    records = {"AU-3|audit_content_config|aegis-8472": {
        "control_id": "AU-3", "project": "aegis-8472", "region": "global",
        "resource_type": "audit_content_config", "resource_id": "aegis-8472",
        "reason": "data log types off", "collected_at": "2026-06-15T01:49:01Z"}}

    body = build_chat_card("run-9", transitions, records, actors=None, ctx=_ctx())
    blob = json.dumps(body)
    assert "AU-3" in blob and "data log types off" in blob


def test_alert_transitions_posts_card_when_records_present():
    publisher = MagicMock()
    posted = {}

    def fake_urlopen(req):  # capture the POST body
        posted["data"] = req.data
        return MagicMock()

    transitions = [{"key": "CP-9|sql|aegis-sql-demo", "from": "PASS", "to": "FAIL",
                    "severity": "high"}]
    records = {"CP-9|sql|aegis-sql-demo": {
        "control_id": "CP-9", "project": "aegis-8472", "region": "europe-west1",
        "resource_type": "sql", "resource_id": "aegis-sql-demo",
        "reason": "backups disabled", "collected_at": "2026-06-15T01:49:01Z"}}

    import urllib.request
    orig = urllib.request.urlopen
    urllib.request.urlopen = fake_urlopen
    try:
        alert_transitions(
            "projects/x/topics/aegis-runs", "run-9", transitions,
            chat_webhook="https://chat.example/webhook", publisher=publisher,
            records=records, actors={}, ctx=_ctx(),
        )
    finally:
        urllib.request.urlopen = orig

    publisher.publish.assert_called_once()
    assert b"cardsV2" in posted["data"]
    assert b"aegis-sql-demo" in posted["data"]
