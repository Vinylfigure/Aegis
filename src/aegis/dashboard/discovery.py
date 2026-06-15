"""View D — Coverage & discovery (the completeness + auto-capture story).

Coverage map: a projects × regions matrix proving nothing in scope was missed.
Auto-capture: resources first seen in the latest run (newly discovered) plus
unenrolled-but-eligible FINDINGs — the visible proof that a newly-added data source is
picked up automatically by the CAI-feed → Pub/Sub → scoped-run pipeline.
"""

from __future__ import annotations

import streamlit as st

from aegis.config import Config
from aegis.dashboard import data


def render(config: Config, records: list[dict], first_seen: dict[str, dict],
           run_recon: dict | None, latest_run: str | None) -> None:
    st.subheader("Coverage & discovery")
    st.caption("How we know we didn't miss a project/region — and how new data sources get "
               "captured automatically.")
    if not records:
        st.info("No evidence indexed yet.")
        return

    # ---- Coverage map: projects × regions ----
    st.markdown("#### Coverage map (projects × regions)")
    cm = data.coverage_matrix(records)
    grid = []
    for p in cm["projects"]:
        row = {"project": p}
        for rg in cm["regions"]:
            row[rg] = cm["cells"].get((p, rg), 0)
        grid.append(row)
    st.dataframe(grid, width="stretch", hide_index=True)
    st.caption("Each cell = resource-checks evidenced for that project×region. A zero where "
               "resources exist is a completeness gap (run FAIL).")
    if run_recon is not None:
        pbs = run_recon.get("population_by_source", {})
        st.caption(f"Two-source reconciliation (latest run): CAI {pbs.get('cai', '?')} vs "
                   f"list-API {pbs.get('list_api', '?')} · delta {run_recon.get('delta', 0)} · "
                   f"boundary {', '.join(run_recon.get('coverage_boundary', [])) or '—'}.")

    st.divider()

    # ---- Auto-capture / discovery ----
    st.markdown("#### Auto-capture of new data sources")
    st.markdown("New Cloud SQL instances and Compute disks are picked up automatically: "
                "**Cloud Asset Inventory feed → Pub/Sub → debounced Cloud Run trigger → scoped "
                "collection run**. Org-wide discovery means new projects/regions enroll without "
                "config changes.")

    newly = sorted({(k.split("|")[1], k.split("|")[2], k.split("|")[3], k.split("|")[0])
                    for k, v in first_seen.items() if latest_run and v.get("first_run") == latest_run})
    if newly:
        st.markdown(f"**First seen in the latest run ({latest_run}):**")
        st.dataframe([{"project": p, "region": rg, "resource": rid, "control": cid}
                      for p, rg, rid, cid in newly], width="stretch", hide_index=True)
    else:
        st.caption("No newly-discovered resources in the latest run (steady state).")

    findings = (run_recon or {}).get("unenrolled_findings", [])
    eligible = [f for f in findings if f.get("finding") not in
                ("project_uncovered", "region_uncovered")]
    if eligible:
        st.markdown("**Unenrolled-but-eligible (FINDING) — discovered, awaiting a compliant backup:**")
        st.json(eligible)
    else:
        st.caption("No unenrolled-but-eligible resources outstanding.")
