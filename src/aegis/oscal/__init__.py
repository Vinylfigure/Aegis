"""OSCAL export (stretch artifact, PRD §3/§15) — a PROJECTION of evidence.

A per-run OSCAL Assessment-Results document is derived from an existing, already
written `EvidenceRecord`. It is NOT a new evidence type and NEVER a second source
of truth: the frozen evidence schema is untouched and the authoritative verdict
still lives in the WORM record. These functions are PURE and deterministic
(uuid5 over the record hash; timestamps sourced from the record, never a clock)
so the document is recomputable, exactly like the verdicts.
"""

from aegis.oscal.assessment_results import (
    build_assessment_results,
    record_to_finding,
    record_to_observation,
)

__all__ = [
    "build_assessment_results",
    "record_to_finding",
    "record_to_observation",
]
