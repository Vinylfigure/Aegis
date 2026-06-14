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


# --- multi-project FLEET boundary -------------------------------------------


def test_boundary_scope_defaults_to_org():
    cfg = load_config({"AEGIS_ORG_ID": "12345"})
    assert cfg.boundary_folder == ""
    assert cfg.boundary_scope() == "organizations/12345"


def test_boundary_scope_uses_folder_when_set():
    cfg = load_config({"AEGIS_ORG_ID": "12345", "AEGIS_BOUNDARY_FOLDER": "67890"})
    assert cfg.boundary_scope() == "folders/67890"


def test_projects_parsed_from_comma_separated_env():
    cfg = load_config({"AEGIS_PROJECTS": "a, b ,c"})
    assert cfg.projects == ["a", "b", "c"]


def test_projects_empty_by_default():
    cfg = load_config({"AEGIS_PROJECT": "p"})
    assert cfg.projects == []
