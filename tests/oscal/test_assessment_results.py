"""OSCAL Assessment-Results projection — determinism + the UNKNOWN→satisfied guard.

The OSCAL doc is a PURE projection of one immutable EvidenceRecord: same record →
byte-identical doc, and a non-PASS verdict (especially UNKNOWN) must NEVER map to
`satisfied`. Offline/deterministic — no network, no clock.
"""

import pytest

from aegis.oscal import (
    build_assessment_results,
    record_to_finding,
    record_to_observation,
)
from aegis.schema import EvidenceRecord, Resource


def _record(assessment="PASS", reason="all required event-class log types enabled") -> EvidenceRecord:
    return EvidenceRecord(
        run_id="2026-06-14T03:00:00Z-7f3a",
        control_id="AU-3",
        framework_refs=["FedRAMP-High:AU-3", "FedRAMP-High:AU-3(1)"],
        resource=Resource("aegis-8472", "global", "audit_content_config", "aegis-8472"),
        collected_at="2026-06-14T03:00:11Z",
        collector_version="0.1.0",
        policy_version="2026.06.1",
        source_endpoint="cloudresourcemanager.projects.getIamPolicy",
        raw_observation={"enabled_log_types": ["ADMIN_READ", "DATA_READ", "DATA_WRITE"]},
        assessment=assessment,
        reason=reason,
    ).stamped()


def test_envelope_has_required_oscal_structure():
    doc = build_assessment_results(_record())
    ar = doc["assessment-results"]
    assert ar["uuid"]
    md = ar["metadata"]
    assert md["title"] and md["last-modified"] == "2026-06-14T03:00:11Z"
    assert md["oscal-version"] and md["version"]
    assert ar["import-ap"]["href"]
    result = ar["results"][0]
    assert result["observations"] and result["findings"]


def test_observation_and_finding_link_via_uuid():
    rec = _record()
    obs = record_to_observation(rec)
    finding = record_to_finding(rec)
    assert obs["methods"] == ["TEST"]
    assert finding["related-observations"][0]["observation-uuid"] == obs["uuid"]


def test_pass_maps_to_satisfied():
    finding = record_to_finding(_record("PASS"))
    assert finding["target"]["status"]["state"] == "satisfied"
    assert "remarks" not in finding  # a clean PASS carries no exception remark


@pytest.mark.parametrize("assessment", ["FAIL", "UNKNOWN", "FINDING"])
def test_non_pass_never_satisfied_and_names_state(assessment):
    finding = record_to_finding(_record(assessment, reason="r"))
    assert finding["target"]["status"]["state"] == "not-satisfied"
    assert assessment in finding["remarks"]  # the original state is named, not hidden


def test_unknown_never_serializes_as_satisfied():
    """PRD edge-case 4: loss of visibility must not read as compliance in OSCAL."""
    doc = build_assessment_results(_record("UNKNOWN", reason="loss of visibility"))
    states = [
        f["target"]["status"]["state"]
        for f in doc["assessment-results"]["results"][0]["findings"]
    ]
    assert "satisfied" not in states


def test_projection_is_deterministic():
    rec = _record()
    assert build_assessment_results(rec) == build_assessment_results(rec)
    # uuids are stable across calls (uuid5 over the record hash), not random
    assert record_to_finding(rec)["uuid"] == record_to_finding(rec)["uuid"]


def test_optional_jsonschema_smoke():
    """If jsonschema is installed, the doc is at least a valid JSON object graph."""
    jsonschema = pytest.importorskip("jsonschema")
    doc = build_assessment_results(_record())
    # Minimal structural schema — full OSCAL schema validation is an opt-in CI step
    # against the pinned usnistgov/oscal-content release.
    schema = {
        "type": "object",
        "required": ["assessment-results"],
        "properties": {
            "assessment-results": {
                "type": "object",
                "required": ["uuid", "metadata", "import-ap", "results"],
            }
        },
    }
    jsonschema.validate(doc, schema)
