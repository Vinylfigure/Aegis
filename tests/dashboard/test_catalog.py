"""Control catalog — completeness of metadata + config rendering (pure, offline)."""

from __future__ import annotations

import pytest

from aegis.dashboard import catalog


def test_every_entry_has_core_metadata():
    for cid, c in catalog.CATALOG.items():
        assert c.element and c.fedramp and c.domain, f"{cid} missing core metadata"
        assert c.responsibility in ("entity", "inherited")
        assert c.domain in (catalog.DOMAIN_AUDIT, catalog.DOMAIN_BACKUP)


def test_frameworks_for():
    assert catalog.frameworks_for("AU-2") == ["FedRAMP-High", "SOC 2"]
    assert catalog.frameworks_for("CM-5") == ["FedRAMP-High"]  # no SOC2 ref
    assert catalog.frameworks_for("does-not-exist") == []


def test_control_meta_unknown_is_safe_placeholder():
    m = catalog.control_meta("ZZ-99")
    assert m.element and m.fedramp == "" and m.domain == ""


def test_render_config_known_fields_only():
    cfg = dict(catalog.render_config(
        {"retention_seconds": 31536000, "retention_locked": True, "_internal": "x"}))
    assert cfg["Retention"] == "365d"
    assert cfg["Retention locked"] == "yes"
    assert "_internal" not in cfg  # unknown/internal keys skipped


def test_render_config_surfaces_errors_never_hides_unknown():
    cfg = catalog.render_config({"error": "PermissionDenied"})
    assert cfg == [("Read error", "PermissionDenied")]


@pytest.mark.parametrize("raw,label,value", [
    ({"retained_copies": 3}, "Retained copies", "3"),
    ({"pitr": True}, "Point-in-time recovery", "yes"),
    ({"last_backup_age_h": float("inf")}, "Last backup age", "∞"),
    ({"exemptedMembers": []}, "Exempted members", "none"),
    ({"members": ["a", "b", "c"]}, "Principals with access", "3"),
])
def test_render_config_formatters(raw, label, value):
    assert dict(catalog.render_config(raw))[label] == value
