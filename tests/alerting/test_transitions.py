"""Transition-detection tests (PRD §8 — alert on transitions, not levels).

`alerting` must import without the google-cloud SDKs (lazy publisher import);
the Pub/Sub publisher is injected as a mock.
"""

from unittest.mock import MagicMock

from aegis import alerting
from aegis.alerting import alert_transitions, compute_transitions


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
