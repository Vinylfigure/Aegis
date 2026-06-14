"""View C — per-control Operational System Inventory (OSI).

In-scope resources supporting each control, split entity-responsible vs
inherited-from-GCP (the documented `data.INHERITED_FROM_GCP` mapping), plus the
latest run's completeness state and unenrolled findings.
"""

from __future__ import annotations

import streamlit as st

from aegis.config import Config
from aegis.dashboard import data


def render(config: Config, rows: list[dict], latest_run: str | None) -> None:
    st.subheader("Operational System Inventory — per control")
    st.caption(
        "Resources in scope for each control, split into entity-responsible vs "
        "inherited-from-the-GCP-substrate."
    )
    if not rows:
        st.info("No evidence indexed yet.")
        return

    # Run-state + completeness from the authoritative reconciliation run object.
    if latest_run:
        recon = data.load_run_object(config, latest_run, "reconciliation")
        if recon:
            findings = recon.get("unenrolled_findings", [])
            boundary = recon.get("coverage_boundary", [])
            cols = st.columns(3)
            cols[0].metric("Two-source delta", recon.get("delta", "—"))
            cols[1].metric("Unenrolled findings", len(findings))
            cols[2].metric("Coverage boundary types", len(boundary))
            if findings:
                with st.expander("Unenrolled / population findings"):
                    st.json(findings)

    split = data.partition_osi(rows)
    for control_id, parts in sorted(split.items()):
        with st.expander(f"{control_id} — {len(parts['entity']) + len(parts['inherited'])} resource(s)"):
            if parts["inherited"]:
                st.markdown("**Inherited from GCP** (substrate-satisfied)")
                st.dataframe([_view(r) for r in parts["inherited"]], use_container_width=True)
            if parts["entity"]:
                st.markdown("**Entity-responsible** (customer-configured)")
                st.dataframe([_view(r) for r in parts["entity"]], use_container_width=True)


def _view(r: dict) -> dict:
    return {k: r.get(k) for k in ("project", "region", "resource_id", "assessment")}
