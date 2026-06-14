"""Discovery scope + fleet derivation (pure; no GCP SDKs).

Uses a fake CAI client so `enumerate_org` / `list_api_count` run without google-cloud,
and exercises both the legacy bare-org-id scope and the new folder/org scope strings.
"""

from types import SimpleNamespace

from aegis.discovery import (
    DiscoveredResource,
    enumerate_org,
    list_api_count,
    project_ids,
)


class _FakeCai:
    """Records the scope it was called with; returns canned resources/assets."""

    def __init__(self, resources):
        self._resources = resources
        self.search_scope = None
        self.list_parent = None

    def search_all_resources(self, request):
        self.search_scope = request["scope"]
        for r in self._resources:
            yield SimpleNamespace(
                project=f"projects/{r['project']}", location=r.get("location", "global"),
                asset_type=r["asset_type"], name=r["name"])

    def list_assets(self, request):
        self.list_parent = request["parent"]
        for r in self._resources:
            yield SimpleNamespace(name=r["name"])


_RES = [
    {"project": "p1", "asset_type": "cloudresourcemanager.googleapis.com/Project",
     "name": "//cloudresourcemanager.googleapis.com/projects/p1"},
    {"project": "p2", "asset_type": "storage.googleapis.com/Bucket",
     "name": "//storage.googleapis.com/buckets/b"},
    {"project": "p1", "asset_type": "compute.googleapis.com/Disk",
     "name": "//compute.googleapis.com/disks/d"},
]


def test_project_ids_distinct_sorted():
    resources = [
        DiscoveredResource("p2", "global", "t", "n1"),
        DiscoveredResource("p1", "global", "t", "n2"),
        DiscoveredResource("p1", "europe-west1", "t", "n3"),
        DiscoveredResource("", "global", "t", "n4"),  # empty project dropped
    ]
    assert project_ids(resources) == ["p1", "p2"]


def test_project_ids_from_enumerated_fleet():
    cai = _FakeCai(_RES)
    resources = enumerate_org("123", client=cai)
    assert project_ids(resources) == ["p1", "p2"]


def test_enumerate_org_legacy_bare_org_id_scope():
    cai = _FakeCai(_RES)
    enumerate_org("123", client=cai)
    assert cai.search_scope == "organizations/123"


def test_enumerate_org_folder_scope_passthrough():
    cai = _FakeCai(_RES)
    enumerate_org("folders/456", client=cai)
    assert cai.search_scope == "folders/456"


def test_enumerate_org_org_scope_passthrough():
    cai = _FakeCai(_RES)
    enumerate_org("organizations/789", client=cai)
    assert cai.search_scope == "organizations/789"


def test_list_api_count_folder_scope_passthrough(monkeypatch):
    # `asset_content_type_resource()` lazily imports google-cloud (absent in CI venv);
    # stub it so the scope-passthrough logic is exercised without the SDK.
    import aegis.discovery as disc

    monkeypatch.setattr(disc, "asset_content_type_resource", lambda: 1)
    cai = _FakeCai(_RES)
    n = list_api_count("folders/456", client=cai)
    assert cai.list_parent == "folders/456"
    assert n == len(_RES)
