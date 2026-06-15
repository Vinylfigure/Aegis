"""WORM evidence store — GCS Bucket Lock (PRD §3, §7, §9).

Primary anti-tamper = the locked GCS bucket (objects can't be edited/deleted;
locked retention can't be shortened). The collector SA has WRITE-ONCE
(`storage.objects.create`) only — no delete/overwrite — and a SEPARATE admin
identity owns the lock (SoD: the collector cannot weaken its own evidence store).

Write path: stamp each record (`EvidenceRecord.stamped()`), write the immutable
object, then index it in BigQuery (non-authoritative — never serve verdicts from
BQ; the dashboard pulls the actual WORM object and re-verifies the hash).

GCP clients are imported LAZILY inside functions so this module imports without
the google-cloud SDKs installed (CI/unit tests run on pytest+ruff only; the
clients are mocked or injected via the `client` parameter).
"""

from __future__ import annotations

from aegis.schema import EvidenceRecord


def object_path(record: EvidenceRecord) -> str:
    """Deterministic WORM object key for a record (pure — no GCP).

    Keyed by control × project × region × run × record_hash so a stamped record
    maps to exactly one immutable object.
    """
    return (
        f"{record.control_id}/"
        f"{record.resource.project}/"
        f"{record.resource.region}/"
        f"{record.run_id}/"
        f"{record.record_hash}.json"
    )


def write_record(bucket: str, record: EvidenceRecord, *, client=None) -> str:
    """Write-once the stamped record to the WORM bucket; return the gs:// URI.

    Stamps the record if it is unstamped, then creates the object with
    `if_generation_match=0` so an existing object is NEVER overwritten
    (immutability is enforced at the API level, not just by IAM). `client`
    lets tests inject a fake storage client.
    """
    if not record.record_hash:
        record = record.stamped()

    if client is None:
        from google.cloud import storage  # lazy: not needed for unit tests

        client = storage.Client()

    path = object_path(record)
    blob = client.bucket(bucket).blob(path)
    blob.upload_from_string(
        record.to_json(),
        content_type="application/json",
        if_generation_match=0,  # refuse overwrite — WORM immutability
    )
    return f"gs://{bucket}/{path}"


def index_record(dataset: str, record: EvidenceRecord, *, client=None) -> None:
    """Index a record in BigQuery for navigation only (non-authoritative).

    Inserts one flat row into the `evidence` table in `dataset`. BigQuery is a
    navigation index — verdicts are NEVER served from it. `client` lets tests
    inject a fake bigquery client.
    """
    if client is None:
        from google.cloud import bigquery  # lazy: not needed for unit tests

        client = bigquery.Client()

    row = {
        "run_id": record.run_id,
        "control_id": record.control_id,
        "project": record.resource.project,
        "region": record.resource.region,
        "resource_type": record.resource.type,
        "resource_id": record.resource.id,
        "collected_at": record.collected_at,
        "assessment": record.assessment,
        "record_hash": record.record_hash,
    }
    table = f"{dataset}.evidence"
    errors = client.insert_rows_json(table, [row])
    if errors:
        raise RuntimeError(f"BigQuery index insert failed: {errors}")
