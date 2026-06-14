"""Project one `EvidenceRecord` into a schema-valid OSCAL Assessment-Results doc.

Pure + deterministic (no I/O, no clock, no randomness):
  * Every uuid is `uuid5` over the record hash + a fixed role suffix, so the same
    record always yields the same document (recomputable / re-performable).
  * `last-modified` / `collected` are sourced from `rec.collected_at`, never a wall
    clock — the projection inherits the record's stamped time.
  * Verdict → OSCAL state mapping: PASS → `satisfied`; FAIL/UNKNOWN/FINDING →
    `not-satisfied` with a remark NAMING the original assessment. An UNKNOWN must
    NEVER serialize to `satisfied` (loss of visibility ≠ compliance, PRD edge-case 4).

Targets OSCAL 1.1.x. The document is the stretch "one schema-valid observation +
finding" artifact (PRD §3/§15); validate it against usnistgov OSCAL JSON Schema at
build/CI time (optional `jsonschema` extra), never as a runtime dependency.
"""

from __future__ import annotations

import uuid

from aegis.schema import EvidenceRecord

OSCAL_VERSION = "1.1.2"

# Fixed namespace so uuid5 is stable across processes/runs (deterministic export).
_NS = uuid.UUID("a3e15000-0000-4000-8000-000000000000")


def _uuid(record_hash: str, role: str) -> str:
    """Deterministic uuid5 for an OSCAL element from the record hash + its role."""
    return str(uuid.uuid5(_NS, f"{record_hash}:{role}"))


def record_to_observation(rec: EvidenceRecord) -> dict:
    """One OSCAL `observation` describing how the evidence was gathered."""
    return {
        "uuid": _uuid(rec.record_hash, "observation"),
        "description": (
            f"Aegis collected {rec.control_id} evidence for "
            f"{rec.resource.type} {rec.resource.id} via {rec.source_endpoint}."
        ),
        "methods": ["TEST"],
        "types": ["control-objective"],
        "collected": rec.collected_at,
        "subjects": [
            {"subject-uuid": _uuid(rec.record_hash, "subject"), "type": "resource"}
        ],
        "props": [
            {"name": "control-id", "value": rec.control_id},
            {"name": "resource-id", "value": rec.resource.id},
            {"name": "assessment", "value": rec.assessment},
            {"name": "record-hash", "value": rec.record_hash},
        ],
    }


def record_to_finding(rec: EvidenceRecord) -> dict:
    """One OSCAL `finding` mapping the verdict to a control-satisfaction state.

    Only PASS maps to `satisfied`; every other state (FAIL/UNKNOWN/FINDING) is
    `not-satisfied` with a remark naming it, so an unverified/unknown verdict can
    never read as compliant.
    """
    satisfied = rec.assessment == "PASS"
    state = "satisfied" if satisfied else "not-satisfied"
    finding: dict = {
        "uuid": _uuid(rec.record_hash, "finding"),
        "title": f"{rec.control_id} — {rec.resource.id}",
        "description": rec.reason,
        "target": {
            "type": "statement-id",
            "target-id": rec.control_id,
            "status": {"state": state},
        },
        "related-observations": [
            {"observation-uuid": _uuid(rec.record_hash, "observation")}
        ],
    }
    if not satisfied:
        finding["remarks"] = f"Aegis assessment: {rec.assessment}. {rec.reason}"
    return finding


def build_assessment_results(rec: EvidenceRecord) -> dict:
    """Wrap one observation + finding in a minimal, schema-valid OSCAL envelope."""
    return {
        "assessment-results": {
            "uuid": _uuid(rec.record_hash, "assessment-results"),
            "metadata": {
                "title": f"Aegis Assessment Results — run {rec.run_id}",
                "last-modified": rec.collected_at,
                "version": rec.policy_version,
                "oscal-version": OSCAL_VERSION,
            },
            "import-ap": {"href": "#aegis-assessment-plan"},
            "results": [
                {
                    "uuid": _uuid(rec.record_hash, "result"),
                    "title": f"Aegis control evaluation — {rec.control_id}",
                    "description": (
                        "Deterministic re-performable evidence projected from one "
                        "immutable Aegis WORM record."
                    ),
                    "start": rec.collected_at,
                    "observations": [record_to_observation(rec)],
                    "findings": [record_to_finding(rec)],
                }
            ],
        }
    }
