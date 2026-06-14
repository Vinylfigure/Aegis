"""WORM evidence store — GCS Bucket Lock (PRD §3, §7, §9).

Primary anti-tamper = the locked GCS bucket (objects can't be edited/deleted;
locked retention can't be shortened). The collector SA has WRITE-ONCE
(`storage.objects.create`) only — no delete/overwrite — and a SEPARATE admin
identity owns the lock (SoD: the collector cannot weaken its own evidence store).

Write path: stamp each record (`EvidenceRecord.stamped()`), write the immutable
object, then index it in BigQuery (non-authoritative — never serve verdicts from
BQ; the dashboard pulls the actual WORM object and re-verifies the hash).

STUB: signatures only. Implemented later via google-cloud-storage / -bigquery.
"""

from __future__ import annotations

from aegis.schema import EvidenceRecord


def write_record(bucket: str, record: EvidenceRecord) -> str:
    """Write-once the stamped record to the WORM bucket; return the object URI."""
    raise NotImplementedError("WORM write via google-cloud-storage — implemented later")


def index_record(dataset: str, record: EvidenceRecord) -> None:
    """Index a record in BigQuery for navigation only (non-authoritative)."""
    raise NotImplementedError("BigQuery index — implemented later")
