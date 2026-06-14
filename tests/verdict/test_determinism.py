"""Purity / re-performance tests (PRD §6 accuracy contract).

The verdict must be a PURE function of raw_observation: identical input → identical
output, every time, with no mutation of the input. The evidence record's stored
hash must recompute exactly (re-performance asserts equality).
"""

import copy

from aegis.schema import EvidenceRecord, Resource
from aegis.verdict import VERDICTS
from tests.verdict.test_verdict_examples import CASES


def test_verdicts_are_repeatable_and_nonmutating():
    for key, raw, _ in CASES:
        snapshot = copy.deepcopy(raw)
        first = VERDICTS[key](raw)
        second = VERDICTS[key](raw)
        assert first == second, f"{key} not deterministic across calls"
        assert raw == snapshot, f"{key} mutated its raw_observation input"


def test_record_hash_reperforms():
    rec = EvidenceRecord(
        run_id="2026-06-13T03:00:00Z-7f3a",
        control_id="AU-11",
        framework_refs=["FedRAMP-High:AU-11"],
        resource=Resource("cw-prod-eu", "europe-west1", "logging_sink_destination", "gs://x"),
        collected_at="2026-06-13T03:00:11Z",
        collector_version="0.1.0",
        policy_version="2026.06.1",
        source_endpoint="storage.buckets.get",
        raw_observation={"retention_seconds": 31536000, "retention_locked": True},
        assessment="PASS",
        reason="≥365d and locked",
    ).stamped()

    assert rec.record_hash.startswith("sha256:")
    assert rec.verify_hash(), "stored hash must recompute exactly (re-performance)"
