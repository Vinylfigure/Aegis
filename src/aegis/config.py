"""Aegis runtime configuration (PRD §9) — config, not secrets.

These values are plain configuration (org/project/region/bucket names). Real
secrets live in Secret Manager and are mounted via the attached SA — never here.
`load_config` is a PURE function of an env mapping (defaults to `os.environ`) so
it is trivially testable without touching the process environment.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

DEFAULT_POLICY_VERSION = "2026.06.1"
DEFAULT_COLLECTOR_VERSION = "0.1.0"


@dataclass(frozen=True)
class Config:
    project: str
    org_id: str
    region: str
    evidence_bucket: str
    dataset: str
    topic: str
    regions: list[str] = field(default_factory=list)
    policy_version: str = DEFAULT_POLICY_VERSION
    collector_version: str = DEFAULT_COLLECTOR_VERSION
    # Optional event-driven SCOPE: when set, the run collects ONLY this changed
    # asset (type, optionally a specific resource) instead of a full org sweep.
    # The hourly scheduled run leaves these empty (full-sweep completeness floor).
    scope_asset_type: str = ""
    scope_asset_name: str = ""
    # Multi-project FLEET boundary. When `boundary_folder` is set, discovery scopes to
    # that folder (a subtree of the org); otherwise the whole organization. `projects`
    # is an explicit override of the discovered fleet (comma-separated env), used mostly
    # for testing — when empty the fleet is derived from discovery.
    boundary_folder: str = ""
    projects: list[str] = field(default_factory=list)

    def scope(self) -> dict | None:
        """The event scope as a dict, or None for a full-sweep run."""
        if not self.scope_asset_type:
            return None
        return {"asset_type": self.scope_asset_type, "asset_name": self.scope_asset_name}

    def boundary_scope(self) -> str:
        """CAI scope parent for fleet discovery: a folder subtree, else the whole org."""
        if self.boundary_folder:
            return f"folders/{self.boundary_folder}"
        return f"organizations/{self.org_id}"


def load_config(env: dict | None = None) -> Config:
    """Build a frozen Config from an env mapping (defaults to os.environ).

    Pure + testable: pass an explicit dict to avoid mutating the process env.
    `AEGIS_REGIONS` is a comma-separated list; when unset it falls back to the
    single `AEGIS_REGION`.
    """
    src = os.environ if env is None else env

    region = src.get("AEGIS_REGION", "")
    regions_raw = src.get("AEGIS_REGIONS", "")
    if regions_raw:
        regions = [r.strip() for r in regions_raw.split(",") if r.strip()]
    elif region:
        regions = [region]
    else:
        regions = []

    projects_raw = src.get("AEGIS_PROJECTS", "")
    projects = [p.strip() for p in projects_raw.split(",") if p.strip()] if projects_raw else []

    return Config(
        project=src.get("AEGIS_PROJECT", ""),
        org_id=src.get("AEGIS_ORG_ID", ""),
        region=region,
        evidence_bucket=src.get("AEGIS_EVIDENCE_BUCKET", ""),
        dataset=src.get("AEGIS_DATASET", ""),
        topic=src.get("AEGIS_TOPIC", ""),
        regions=regions,
        policy_version=src.get("AEGIS_POLICY_VERSION", DEFAULT_POLICY_VERSION),
        collector_version=src.get("AEGIS_COLLECTOR_VERSION", DEFAULT_COLLECTOR_VERSION),
        scope_asset_type=src.get("AEGIS_SCOPE_ASSET_TYPE", ""),
        scope_asset_name=src.get("AEGIS_SCOPE_ASSET_NAME", ""),
        boundary_folder=src.get("AEGIS_BOUNDARY_FOLDER", ""),
        projects=projects,
    )
