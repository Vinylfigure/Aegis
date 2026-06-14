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

from dataclasses import dataclass, field

# In-scope asset types (the coverage boundary). Collector 1 = bucket/sink/project;
# Collector 2 (type-driven enrollment) = Cloud SQL instances + Compute disks.
C1_ASSET_TYPES = [
    "storage.googleapis.com/Bucket",
    "logging.googleapis.com/LogSink",
    "cloudresourcemanager.googleapis.com/Project",
    "sqladmin.googleapis.com/Instance",
    "compute.googleapis.com/Disk",
]

# Asset types that count as a "data store" for Data Access logging eligibility
# (PRD §1 / Assumption 3): a project holding one of these labelled regulated is
# in scope. Extendable to BigQuery datasets / Spanner instances as collectors grow.
DATA_STORE_ASSET_TYPES = {
    "sqladmin.googleapis.com/Instance",
}

# The label that opts a data store into Data Access logging scope.
DATA_CLASSIFICATION_LABEL = "data-classification"
REGULATED_LABEL_VALUE = "regulated"


@dataclass(frozen=True)
class DiscoveredResource:
    project: str
    region: str
    asset_type: str
    name: str
    labels: dict[str, str] = field(default_factory=dict)


def _err(exc: Exception) -> dict:
    return {"error": type(exc).__name__, "detail": str(exc)[:200]}


def _as_scope(parent: str) -> str:
    """Coerce a scope argument into a CAI parent string.

    Backward-compatible: a bare org id (no resource prefix) becomes
    `organizations/<id>`; an already-qualified scope (`organizations/…`,
    `folders/…`, `projects/…`) is passed through unchanged. This lets callers pass
    either a raw org id (legacy) or a `Config.boundary_scope()` folder/org string.
    """
    if "/" in parent:
        return parent
    return f"organizations/{parent}"


def project_ids(resources: list[DiscoveredResource]) -> list[str]:
    """Distinct, sorted project ids across discovered resources (the fleet).

    Derives the fleet from each resource's `.project` (so the host project is
    included whenever it owns any in-scope resource). Empty projects are dropped.
    """
    return sorted({r.project for r in resources if r.project})


def project_regions(resources: list[DiscoveredResource]) -> set[tuple[str, str]]:
    """Distinct (project, region) pairs of REGION-BEARING in-scope resources.

    The completeness denominator is keyed by project × region (PRD §1, §15): a
    region holding in-scope resources but producing no record is a run FAIL, not a
    silent omission. Global singletons (Projects, LogSinks → region "global") are
    excluded — they are not regional, so they never create a region obligation.
    """
    return {
        (r.project, r.region)
        for r in resources
        if r.project and r.region and r.region != "global"
    }


def data_access_eligible_projects(resources: list[DiscoveredResource]) -> set[str]:
    """Projects in scope for Data Access logging (Assumption 3, label-driven).

    A project is eligible iff it holds ≥1 in-scope DATA STORE labelled
    `data-classification=regulated`. Eligibility is per-PROJECT because GCP Data
    Access logging is a project/service-level auditConfig, not a per-store switch.
    The label can bring a store into scope but the absence of a label leaves an
    unlabelled store out of scope — a known, documented blind spot (PRD §3); the
    type+environment floor is the future hardening.
    """
    return {
        r.project
        for r in resources
        if r.project
        and r.asset_type in DATA_STORE_ASSET_TYPES
        and r.labels.get(DATA_CLASSIFICATION_LABEL) == REGULATED_LABEL_VALUE
    }


def enumerate_org(
    organization_id: str,
    *,
    client=None,
    asset_types: list[str] | None = None,
    asset_name: str | None = None,
) -> list[DiscoveredResource]:
    """Enumerate in-scope assets across the boundary via CAI (deterministic).

    `organization_id` is a scope parent: a bare org id (legacy) OR a qualified
    `organizations/…` / `folders/…` / `projects/…` string (multi-project fleet
    boundary via `Config.boundary_scope()`). `asset_types` narrows the enumeration
    to a single changed type for event-driven scoped runs (default: the full C1
    boundary). `asset_name` further filters to one exact resource (the changed
    asset) so a scoped run touches just that resource.
    """
    if client is None:
        from google.cloud import asset_v1

        client = asset_v1.AssetServiceClient()

    scope = _as_scope(organization_id)
    out: list[DiscoveredResource] = []
    for r in client.search_all_resources(
        request={"scope": scope, "asset_types": asset_types or C1_ASSET_TYPES}
    ):
        if asset_name and r.name != asset_name:
            continue  # scoped run: only the changed resource
        out.append(
            DiscoveredResource(
                project=(r.project or "").replace("projects/", ""),
                region=r.location or "global",
                asset_type=r.asset_type,
                name=r.name,
                labels=dict(r.labels) if getattr(r, "labels", None) else {},
            )
        )
    return out


def list_api_count(
    organization_id: str,
    *,
    client=None,
    asset_types: list[str] | None = None,
    asset_name: str | None = None,
) -> int:
    """Independent second-source count of the same population (CAI list, separate call).

    Two non-adversarial-but-independently-fallible reads of the population catch
    ingestion lag / pagination bugs (PRD §6). Here the second source is a distinct
    CAI `list_assets` enumeration; per-service list APIs are added with each collector.
    For scoped runs the same `asset_types` / `asset_name` narrowing is applied so the
    two sources reconcile over the SAME (scoped) population.
    """
    if client is None:
        from google.cloud import asset_v1

        client = asset_v1.AssetServiceClient()

    parent = _as_scope(organization_id)
    count = 0
    for asset in client.list_assets(
        request={
            "parent": parent,
            "asset_types": asset_types or C1_ASSET_TYPES,
            "content_type": asset_content_type_resource(),
        }
    ):
        if asset_name and asset.name != asset_name:
            continue
        count += 1
    return count


def asset_content_type_resource() -> int:
    """RESOURCE content type for list_assets (lazy enum access)."""
    from google.cloud import asset_v1

    return asset_v1.ContentType.RESOURCE


def discover(
    organization_id: str,
    *,
    client=None,
    asset_types: list[str] | None = None,
    asset_name: str | None = None,
) -> tuple[list[DiscoveredResource], int]:
    """Return (CAI-enumerated resources, independent list-API count) for reconciliation.

    Pass `asset_types` / `asset_name` for an event-driven scoped run; both sources are
    narrowed identically so reconciliation compares like-for-like over the scoped subset.
    """
    resources = enumerate_org(
        organization_id, client=client, asset_types=asset_types, asset_name=asset_name
    )
    second = list_api_count(
        organization_id, client=client, asset_types=asset_types, asset_name=asset_name
    )
    return resources, second
