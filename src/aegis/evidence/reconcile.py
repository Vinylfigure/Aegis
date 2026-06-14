"""Completeness & accuracy engine (PRD §6) — the IPE differentiator.

Two independent populations (CAI enumeration AND per-service list APIs) are
reconciled per run. Agreement = completeness demonstrated; disagreement = named
gap → run FAIL. Emits the per-run ReconciliationRecord.

Run states (PRD §2): `complete` (0 unaccounted), `incomplete` (≥1 unaccounted →
run FAIL + alert), `partial` (finished with N UNKNOWN → alert, counts against
completeness). A run is never silently successful.

STUB: orchestration only; the count-disagreement verdict already exists as
`aegis.verdict.engine.completeness` and is tested in `tests/verdict/`.
"""

from __future__ import annotations

from aegis.schema import ReconciliationRecord


def reconcile(run_id: str, cai_count: int, list_api_count: int,
              coverage_boundary: list[str]) -> ReconciliationRecord:
    raise NotImplementedError("two-source reconciliation orchestration — implemented later")
