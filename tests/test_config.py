"""Config / scope parsing (pure; no process-env mutation)."""

from aegis.config import load_config


def test_full_sweep_has_no_scope():
    cfg = load_config({"AEGIS_PROJECT": "p", "AEGIS_ORG_ID": "o"})
    assert cfg.scope() is None


def test_scope_from_env():
    cfg = load_config({
        "AEGIS_PROJECT": "p",
        "AEGIS_SCOPE_ASSET_TYPE": "storage.googleapis.com/Bucket",
        "AEGIS_SCOPE_ASSET_NAME": "//storage.googleapis.com/buckets/x",
    })
    assert cfg.scope() == {
        "asset_type": "storage.googleapis.com/Bucket",
        "asset_name": "//storage.googleapis.com/buckets/x",
    }


def test_scope_type_without_name():
    cfg = load_config({"AEGIS_SCOPE_ASSET_TYPE": "compute.googleapis.com/Disk"})
    assert cfg.scope() == {"asset_type": "compute.googleapis.com/Disk", "asset_name": ""}
