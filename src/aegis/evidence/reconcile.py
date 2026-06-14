"""Completeness & accuracy engine (PRD §6) — the IPE differentiator.

Two independent populations (CAI enumeration AND per-service list APIs) are
reconciled per run. Agreement = completeness demonstrated; disagreement = named
gap → run FAIL. Emits the per-run ReconciliationRecord.

Run states (PRD §2): `complete` (0 unaccounted), `incomplete` (≥1 unaccounted →
run FAIL + alert), `partial` (finished with N UNKNOWN → alert, counts against
completeness). A run is never silently successful.

Everything here is PURE (no I/O, no clock, no GCP) so it is importable and
testable without the google-cloud SDKs.
"""

from __future__ import annotations

from aegis.schema import ReconciliationRecord, RunDigestRecord, run_digest


def run_state(unaccounted: int, unknown_count: int, population_gaps: int = 0) -> str:
    """Map completeness counts to a run state (pure).

    `incomplete` if any resource is unaccounted for (two-source delta) OR any
    project/region in the boundary produced no record (`population_gaps` > 0) —
    either is a population gap → run FAIL. Else `partial` if any verdict is UNKNOWN
    (finished but with lost visibility); else `complete`.
    """
    if unaccounted > 0 or population_gaps > 0:
        return "incomplete"
    if unknown_count > 0:
        return "partial"
    return "complete"


def population_findings(
    projects: list[str],
    covered_projects: set[str],
    expected_pairs: set[tuple[str, str]],
    covered_pairs: set[tuple[str, str]],
    *,
    scoped: bool,
) -> tuple[list[dict], int]:
    """Per-project and per-(project×region) completeness gaps (pure).

    Returns ``(findings, population_gaps)``. A fleet project that produced no record
    is a `project_uncovered` finding; a boundary (project, region) that produced no
    record is a `region_uncovered` finding — both are population gaps → run FAIL.

    On a SCOPED event run, completeness is NOT asserted at all: a narrowed subset
    covers a single changed asset and must never be read as org-wide completeness
    (the hourly full sweep remains that proof). Both project and region gaps are
    therefore suppressed when `scoped` is True.
    """
    if scoped:
        return [], 0
    uncovered_projects = sorted(set(projects) - covered_projects)
    findings: list[dict] = [
        {"finding": "project_uncovered", "project": p} for p in uncovered_projects
    ]
    uncovered_pairs = sorted(expected_pairs - covered_pairs)
    findings += [
        {"finding": "region_uncovered", "project": p, "region": rg}
        for p, rg in uncovered_pairs
    ]
    gaps = len(uncovered_projects) + len(uncovered_pairs)
    return findings, gaps


def reconcile(
    run_id: str,
    cai_count: int,
    list_api_count: int,
    coverage_boundary: list[str],
    unenrolled_findings: list[dict] | None = None,
) -> ReconciliationRecord:
    """Reconcile the two independent populations into a ReconciliationRecord (pure).

    delta = absolute disagreement between the sources; extracted_count = the
    conservative minimum of the two (a record only counts once both sources see
    it). A non-zero delta is a named completeness gap.
    """
    return ReconciliationRecord(
        run_id=run_id,
        population_by_source={"cai": cai_count, "list_api": list_api_count},
        extracted_count=min(cai_count, list_api_count),
        delta=abs(cai_count - list_api_count),
        coverage_boundary=list(coverage_boundary),
        unenrolled_findings=list(unenrolled_findings or []),
    )


def build_run_digest(
    run_id: str,
    record_hashes: list[str],
    prev_run_digest: str = "",
) -> RunDigestRecord:
    """Build the per-run integrity digest, chaining the prior run (pure).

    Delegates the hash to `schema.run_digest` (sorted hashes; parallel
    collection has no order) so the digest re-performs exactly at read time.
    """
    return RunDigestRecord(
        run_id=run_id,
        run_digest=run_digest(record_hashes, prev_run_digest),
        prev_run_digest=prev_run_digest,
        record_count=len(record_hashes),
    )
