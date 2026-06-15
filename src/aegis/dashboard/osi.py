"""View C — Operational System Inventory (OSI).

Every in-scope resource-check across all controls as one filterable, exportable table:
control · framework · element · project/region · resource · status · first-seen ·
responsibility. The flat inventory answers "what is in scope and is each item meeting
its control?"; the per-control configuration drill-down lives on the Executive view.
"""

from __future__ import annotations

import streamlit as st

from aegis.config import Config
from aegis.dashboard import catalog


def _rows(records: list[dict], first_seen: dict[str, dict]) -> list[dict]:
    out = []
    for r in records:
        meta = catalog.control_meta(r["control_id"])
        key = f"{r['control_id']}|{r['project']}|{r['region']}|{r['resource_id']}"
        fs = first_seen.get(key, {})
        out.append({
            "control": r["control_id"],
            "framework": " · ".join(catalog.frameworks_for(r["control_id"])) or "—",
            "element": meta.element,
            "project": r["project"],
            "region": r["region"],
            "resource": r["resource_id"],
            "status": r["assessment"],
            "responsibility": "inherited" if meta.responsibility == "inherited" else "entity",
            "first_seen_run": fs.get("first_run", "—"),
        })
    return sorted(out, key=lambda x: (x["control"], x["project"], x["region"], x["resource"]))


def render(config: Config, records: list[dict], first_seen: dict[str, dict],
           run_recon: dict | None) -> None:
    st.subheader("Operational System Inventory")
    st.caption("Every in-scope resource-check across both evidence collectors — the population an "
               "auditor samples from. Filter, sort, export. For per-resource configuration, the "
               "audit trail (who/when), and time-out-of-compliance, inspect the control on the "
               "Executive health view.")
    if not records:
        st.info("No evidence indexed yet.")
        return

    rows = _rows(records, first_seen)

    f = st.columns([1.3, 1.3, 1.6, 1])
    controls = sorted({x["control"] for x in rows})
    projects = sorted({x["project"] for x in rows})
    fc = f[0].multiselect("Control", controls, default=controls)
    fp = f[1].multiselect("Project", projects, default=projects)
    fs_states = f[2].multiselect("Status", ["PASS", "FAIL", "UNKNOWN", "FINDING"],
                                 default=["PASS", "FAIL", "UNKNOWN", "FINDING"])
    resp = f[3].selectbox("Responsibility", ["all", "entity", "inherited"])

    view = [x for x in rows if x["control"] in fc and x["project"] in fp
            and x["status"] in fs_states and (resp == "all" or x["responsibility"] == resp)]

    c = st.columns(4)
    c[0].metric("Resource-checks", len(view))
    c[1].metric("Entity-responsible", sum(1 for x in view if x["responsibility"] == "entity"))
    c[2].metric("Inherited from GCP", sum(1 for x in view if x["responsibility"] == "inherited"))
    c[3].metric("Not meeting control", sum(1 for x in view if x["status"] != "PASS"))

    st.dataframe(view, width="stretch", hide_index=True)

    import csv
    import io
    buf = io.StringIO()
    if view:
        w = csv.DictWriter(buf, fieldnames=list(view[0].keys()))
        w.writeheader()
        w.writerows(view)
    st.download_button("Download inventory (CSV)", buf.getvalue(),
                       file_name="aegis_osi.csv", mime="text/csv")
