"""Reconciliation / run-state / run-digest tests (PRD §6). All pure — no GCP."""

from aegis.evidence.reconcile import (
    build_run_digest,
    population_findings,
    reconcile,
    run_state,
)
from aegis.schema import run_digest


def test_run_state_complete():
    assert run_state(0, 0) == "complete"


def test_run_state_partial_on_unknowns():
    assert run_state(0, 3) == "partial"


def test_run_state_incomplete_takes_priority():
    # Unaccounted resources dominate even when there are also UNKNOWNs.
    assert run_state(2, 5) == "incomplete"


def test_run_state_population_gap_is_incomplete():
    # A (project,region) holding in-scope resources but producing no record is a
    # population gap → run FAIL, even when the two-source delta is zero.
    assert run_state(0, 0, population_gaps=1) == "incomplete"
    assert run_state(0, 3, population_gaps=2) == "incomplete"


def test_run_state_zero_population_gap_unchanged():
    assert run_state(0, 0, population_gaps=0) == "complete"
    assert run_state(0, 1, population_gaps=0) == "partial"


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


def test_population_findings_region_gap_full_sweep():
    # p1/europe-west1 holds in-scope resources but produced no record → region gap.
    findings, gaps = population_findings(
        projects=["p1"],
        covered_projects={"p1"},
        expected_pairs={("p1", "europe-west1"), ("p1", "us-central1")},
        covered_pairs={("p1", "us-central1")},
        scoped=False,
    )
    assert gaps == 1
    assert {"finding": "region_uncovered", "project": "p1", "region": "europe-west1"} in findings
    assert run_state(0, 0, gaps) == "incomplete"


def test_population_findings_project_gap_named():
    findings, gaps = population_findings(
        projects=["p1", "p2"],
        covered_projects={"p1"},
        expected_pairs=set(),
        covered_pairs=set(),
        scoped=False,
    )
    assert gaps == 1
    assert {"finding": "project_uncovered", "project": "p2"} in findings


def test_population_findings_scoped_run_skips_completeness():
    # A scoped event run covers only the changed asset — it must NOT assert org-wide
    # completeness, so no gaps are raised even with an uncovered region/project.
    findings, gaps = population_findings(
        projects=["p1", "p2"],
        covered_projects={"p1"},
        expected_pairs={("p1", "europe-west1")},
        covered_pairs=set(),
        scoped=True,
    )
    assert gaps == 0
    assert findings == []


def test_build_run_digest_reperforms():
    hashes = ["sha256:c", "sha256:a", "sha256:b"]
    rec = build_run_digest("run-9", hashes, prev_run_digest="sha256:prev")
    assert rec.record_count == 3
    assert rec.prev_run_digest == "sha256:prev"
    # Re-performance: matches schema.run_digest and is order-independent.
    assert rec.run_digest == run_digest(hashes)
    assert rec.run_digest == run_digest(list(reversed(hashes)))
