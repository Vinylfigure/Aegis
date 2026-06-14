"""Org-wide discovery via Cloud Asset Inventory (PRD §2, §6).

CAI is the 10× enumerator: one org-scoped call regardless of fleet size. The
population is keyed by **project × region** (a region holding in-scope resources
with no record is a run FAIL — PRD §15). Discovery is deterministic — never a
model judgment (PRD §5 AI boundary).

This pass implements the Collector-1 slice: enumerate the in-scope asset types via
CAI AND count them independently via a list API, so `reconcile` can prove the two
populations agree. GCP clients are imported LAZILY (module imports without the SDKs).
"""

from __future__ import annotations

from dataclasses import dataclass

# In-scope asset types (the coverage boundary). Collector 1 = bucket/sink/project;
# Collector 2 (type-driven enrollment) = Cloud SQL instances + Compute disks.
C1_ASSET_TYPES = [
    "storage.googleapis.com/Bucket",
    "logging.googleapis.com/LogSink",
    "cloudresourcemanager.googleapis.com/Project",
    "sqladmin.googleapis.com/Instance",
    "compute.googleapis.com/Disk",
]


@dataclass(frozen=True)
class DiscoveredResource:
    project: str
    region: str
    asset_type: str
    name: str


def _err(exc: Exception) -> dict:
    return {"error": type(exc).__name__, "detail": str(exc)[:200]}


def enumerate_org(organization_id: str, *, client=None) -> list[DiscoveredResource]:
    """Enumerate Collector-1 in-scope assets across the org via CAI (deterministic)."""
    if client is None:
        from google.cloud import asset_v1

        client = asset_v1.AssetServiceClient()

    scope = f"organizations/{organization_id}"
    out: list[DiscoveredResource] = []
    for r in client.search_all_resources(
        request={"scope": scope, "asset_types": C1_ASSET_TYPES}
    ):
        out.append(
            DiscoveredResource(
                project=(r.project or "").replace("projects/", ""),
                region=r.location or "global",
                asset_type=r.asset_type,
                name=r.name,
            )
        )
    return out


def list_api_count(organization_id: str, *, client=None) -> int:
    """Independent second-source count of the same population (CAI list, separate call).

    Two non-adversarial-but-independently-fallible reads of the population catch
    ingestion lag / pagination bugs (PRD §6). Here the second source is a distinct
    CAI `list_assets` enumeration; per-service list APIs are added with each collector.
    """
    if client is None:
        from google.cloud import asset_v1

        client = asset_v1.AssetServiceClient()

    parent = f"organizations/{organization_id}"
    count = 0
    for _ in client.list_assets(
        request={
            "parent": parent,
            "asset_types": C1_ASSET_TYPES,
            "content_type": asset_content_type_resource(),
        }
    ):
        count += 1
    return count


def asset_content_type_resource() -> int:
    """RESOURCE content type for list_assets (lazy enum access)."""
    from google.cloud import asset_v1

    return asset_v1.ContentType.RESOURCE


def discover(organization_id: str, *, client=None) -> tuple[list[DiscoveredResource], int]:
    """Return (CAI-enumerated resources, independent list-API count) for reconciliation."""
    resources = enumerate_org(organization_id, client=client)
    second = list_api_count(organization_id, client=client)
    return resources, second
