"""WORM store tests — object-path determinism + write-once immutability.

No google-cloud SDKs are installed in CI; the storage/bigquery clients are
mocked or injected, and `store` must import without them (lazy imports).
"""

from unittest.mock import MagicMock

import pytest

from aegis.evidence import store
from aegis.evidence.store import index_record, object_path, write_record
from aegis.schema import EvidenceRecord, Resource


def _record(*, stamped=True) -> EvidenceRecord:
    rec = EvidenceRecord(
        run_id="2026-06-13T03:00:00Z-7f3a",
        control_id="AU-11",
        framework_refs=["FedRAMP-High:AU-11"],
        resource=Resource("cw-prod-eu", "europe-west1", "logging_sink", "gs://x"),
        collected_at="2026-06-13T03:00:11Z",
        collector_version="0.1.0",
        policy_version="2026.06.1",
        source_endpoint="storage.buckets.get",
        raw_observation={"retention_seconds": 31536000, "retention_locked": True},
        assessment="PASS",
        reason="≥365d and locked",
    )
    return rec.stamped() if stamped else rec


def test_object_path_is_deterministic_and_structured():
    rec = _record()
    p1 = object_path(rec)
    p2 = object_path(rec)
    assert p1 == p2
    assert p1 == (
        f"AU-11/cw-prod-eu/europe-west1/{rec.run_id}/{rec.record_hash}.json"
    )


def test_write_record_creates_with_if_generation_match_zero():
    rec = _record()
    blob = MagicMock()
    bucket = MagicMock()
    bucket.blob.return_value = blob
    client = MagicMock()
    client.bucket.return_value = bucket

    uri = write_record("aegis-evidence", rec, client=client)

    client.bucket.assert_called_once_with("aegis-evidence")
    bucket.blob.assert_called_once_with(object_path(rec))
    # WORM: must refuse overwrite via if_generation_match=0.
    _, kwargs = blob.upload_from_string.call_args
    assert kwargs["if_generation_match"] == 0
    assert kwargs["content_type"] == "application/json"
    args, _ = blob.upload_from_string.call_args
    assert args[0] == rec.to_json()
    assert uri == f"gs://aegis-evidence/{object_path(rec)}"


def test_write_record_stamps_unstamped_record():
    rec = _record(stamped=False)
    assert rec.record_hash == ""
    blob = MagicMock()
    bucket = MagicMock()
    bucket.blob.return_value = blob
    client = MagicMock()
    client.bucket.return_value = bucket

    uri = write_record("b", rec, client=client)
    # The written path must contain a computed hash, not the empty placeholder.
    assert "sha256:" in uri
    assert uri.endswith(".json")


def test_index_record_inserts_flat_row():
    rec = _record()
    client = MagicMock()
    client.insert_rows_json.return_value = []

    index_record("aegis_evidence", rec, client=client)

    table, rows = client.insert_rows_json.call_args[0]
    assert table == "aegis_evidence.evidence"
    assert rows[0]["run_id"] == rec.run_id
    assert rows[0]["control_id"] == "AU-11"
    assert rows[0]["project"] == "cw-prod-eu"
    assert rows[0]["region"] == "europe-west1"
    assert rows[0]["resource_type"] == "logging_sink"
    assert rows[0]["resource_id"] == "gs://x"
    assert rows[0]["record_hash"] == rec.record_hash
    assert rows[0]["assessment"] == "PASS"


def test_index_record_raises_on_bq_errors():
    rec = _record()
    client = MagicMock()
    client.insert_rows_json.return_value = [{"index": 0, "errors": ["bad"]}]
    with pytest.raises(RuntimeError):
        index_record("ds", rec, client=client)


def test_store_module_imports_without_gcp_sdks():
    # If google-cloud were imported at module top, importing `store` on a
    # pytest+ruff-only box would already have failed at collection time.
    assert hasattr(store, "write_record")
