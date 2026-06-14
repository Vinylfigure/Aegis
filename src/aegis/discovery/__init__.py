"""Org-wide discovery via Cloud Asset Inventory (PRD §2, §6).

CAI is the 10× enumerator: one org-scoped call regardless of fleet size. The
population is keyed by **project × region** (a region holding in-scope resources
with no record is a run FAIL — PRD §15). Discovery is deterministic — never a
model judgment (PRD §5 AI boundary).

STUB: signatures only. Implemented in a later pass via google-cloud-asset.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DiscoveredResource:
    project: str
    region: str
    asset_type: str  # e.g. "sqladmin.googleapis.com/Instance", "compute.googleapis.com/Disk"
    name: str


def enumerate_org(organization_id: str) -> list[DiscoveredResource]:
    """Enumerate in-scope assets across the org via CAI (deterministic).

    The completeness engine independently re-counts via per-service list APIs and
    reconciles the two populations (PRD §6).
    """
    raise NotImplementedError("discovery via Cloud Asset Inventory — implemented later")
