"""Collector 2 — Backup & Restore Validation (PRD §5).

Enrollment is TYPE-DRIVEN: every in-scope Cloud SQL instance and Compute disk
within the boundary is required to have a compliant backup (no label needed).

READ-ONLY reads (idempotent):
  * backup config/schedules, copy posture (≥3 copies / ≥1 online OR equivalent-
    alternative: automated + PITR/binlog + cross/dual/multi-region)
  * PITR-aware freshness (recovery-point currency, not just last-full-backup age)
  * encryption key type + protection level

Restore evidence (CP-9(2)) is a PRE-RUN record: restore latest backup →
throwaway instance → assert integrity invariant (row-count/checksum) → record →
teardown. Never depended on completing on-camera. The restore op also appears in
Admin Activity logs Collector 1 captures (cross-control tie-in).

STUB: signatures only; verdict logic exists and is tested in `tests/verdict/`.
"""

from __future__ import annotations

from aegis.schema import EvidenceRecord

COLLECTOR_VERSION = "0.1.0"


def collect(run_id: str, project: str, region: str) -> list[EvidenceRecord]:
    raise NotImplementedError("backup/restore collector reads — implemented later")
