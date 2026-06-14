"""Collector 1 — Audit Logging & Retention Integrity (PRD §4).

READ-ONLY reads (idempotent):
  * projects.getIamPolicy → auditConfigs (AU-2)
  * org logging.organizations.sinks → destination, include_children, exclusions (AU-6)
  * destination storage.buckets.get → retention, lock state, versioning, CMEK (AU-11/SC-28)
  * IAM on the log/evidence bucket (AU-9(4))
  * Cloud Monitoring alert policies + log-based metrics for the high-risk-change set
    (SI-4 / CA-7 / AU-6(5): SetIamPolicy w/ auditConfigDeltas, IAM grants on the
    evidence bucket + audit-config, sinks.delete, retention/config changes)

Data Access logging is scoped by a TYPE+ENVIRONMENT eligibility floor; the
`data-classification` label narrows within the floor but cannot exempt an
eligible store (an eligible store with logging off is a FAIL, not a finding).

All produced records run through `aegis.verdict` pure functions. STUB: signatures
only; the verdict logic already exists and is tested in `tests/verdict/`.
"""

from __future__ import annotations

from aegis.schema import EvidenceRecord

COLLECTOR_VERSION = "0.1.0"


def collect(run_id: str, project: str, region: str) -> list[EvidenceRecord]:
    raise NotImplementedError("audit-logging collector reads — implemented later")
