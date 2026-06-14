"""Aegis evidence record schema — FROZEN at schema_version 1.0 (PRD §3).

Every collected fact is one immutable record. The verdict is a PURE deterministic
function of `raw_observation`, stamped at write time and recomputable at read time.

DO NOT silently break this schema. If a field must change, bump `SCHEMA_VERSION`
and migrate — historical records stand under the schema/policy they were stamped
with (PRD §6: records are never rewritten when policy_version changes).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, replace
from typing import Any, Literal

SCHEMA_VERSION = "1.0"

# PASS/FAIL/UNKNOWN are the verdict states (UNKNOWN is first-class, never silent).
# FINDING flags an unenrolled-but-eligible resource (alerts, but not a run-FAIL).
Assessment = Literal["PASS", "FAIL", "UNKNOWN", "FINDING"]


def canonical_json(obj: Any) -> str:
    """Deterministic JSON for hashing/re-performance (sorted keys, no whitespace)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def record_hash(raw_observation: dict, source_endpoint: str, collected_at: str) -> str:
    """AU-9(3) crypto-integrity hash over raw_observation + endpoint + timestamp.

    Re-verification recomputes this and asserts equality; powers re-performance.
    """
    payload = canonical_json(
        {
            "raw_observation": raw_observation,
            "source_endpoint": source_endpoint,
            "collected_at": collected_at,
        }
    )
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Resource:
    project: str
    region: str
    type: str
    id: str


@dataclass(frozen=True)
class EvidenceRecord:
    run_id: str
    control_id: str
    framework_refs: list[str]
    resource: Resource
    collected_at: str
    collector_version: str
    policy_version: str
    source_endpoint: str
    raw_observation: dict
    assessment: Assessment
    reason: str
    schema_version: str = SCHEMA_VERSION
    record_hash: str = ""

    def stamped(self) -> "EvidenceRecord":
        """Return a copy with `record_hash` computed (write-time stamping)."""
        return replace(
            self,
            record_hash=record_hash(
                self.raw_observation, self.source_endpoint, self.collected_at
            ),
        )

    def verify_hash(self) -> bool:
        """Re-performance: recompute and compare to the stored hash."""
        expected = record_hash(
            self.raw_observation, self.source_endpoint, self.collected_at
        )
        return self.record_hash == expected

    def to_json(self) -> str:
        return canonical_json(asdict(self))


@dataclass(frozen=True)
class ReconciliationRecord:
    """Per-run completeness/accuracy of THIS run (PRD §3, §6)."""

    run_id: str
    population_by_source: dict[str, int]  # {"cai": 42, "list_api": 42}
    extracted_count: int
    delta: int
    coverage_boundary: list[str]
    unenrolled_findings: list[dict]
    schema_version: str = SCHEMA_VERSION


@dataclass(frozen=True)
class RunDigestRecord:
    """Per-run integrity digest; chains the prior run (PRD §3, §7 extension)."""

    run_id: str
    run_digest: str
    prev_run_digest: str
    record_count: int
    schema_version: str = SCHEMA_VERSION


def run_digest(record_hashes: list[str], prev_run_digest: str = "") -> str:
    """sha256 over the SORTED record hashes (parallel collection has no order)."""
    payload = canonical_json(sorted(record_hashes))
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()
