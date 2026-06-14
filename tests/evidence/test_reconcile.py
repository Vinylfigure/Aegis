"""Reconciliation / run-state / run-digest tests (PRD §6). All pure — no GCP."""

from aegis.evidence.reconcile import build_run_digest, reconcile, run_state
from aegis.schema import run_digest


def test_run_state_complete():
    assert run_state(0, 0) == "complete"


def test_run_state_partial_on_unknowns():
    assert run_state(0, 3) == "partial"


def test_run_state_incomplete_takes_priority():
    # Unaccounted resources dominate even when there are also UNKNOWNs.
    assert run_state(2, 5) == "incomplete"


def test_reconcile_agreement_zero_delta():
    rec = reconcile("run-1", cai_count=42, list_api_count=42, coverage_boundary=["p1"])
    assert rec.delta == 0
    assert rec.extracted_count == 42
    assert rec.population_by_source == {"cai": 42, "list_api": 42}
    assert rec.coverage_boundary == ["p1"]
    assert rec.unenrolled_findings == []


def test_reconcile_disagreement_named_gap():
    rec = reconcile("run-1", cai_count=42, list_api_count=40, coverage_boundary=[])
    assert rec.delta == 2
    assert rec.extracted_count == 40  # conservative minimum


def test_reconcile_carries_unenrolled_findings():
    findings = [{"resource": "gs://x", "reason": "eligible but unenrolled"}]
    rec = reconcile("r", 1, 1, [], unenrolled_findings=findings)
    assert rec.unenrolled_findings == findings


def test_build_run_digest_reperforms():
    hashes = ["sha256:c", "sha256:a", "sha256:b"]
    rec = build_run_digest("run-9", hashes, prev_run_digest="sha256:prev")
    assert rec.record_count == 3
    assert rec.prev_run_digest == "sha256:prev"
    # Re-performance: matches schema.run_digest and is order-independent.
    assert rec.run_digest == run_digest(hashes)
    assert rec.run_digest == run_digest(list(reversed(hashes)))
