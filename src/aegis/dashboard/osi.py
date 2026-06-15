"""View C — Operational System Inventory (asset inventory).

Every in-scope resource-check across all controls as one filterable, exportable table:
resource type · resource · project/region · control · framework · status · first-seen ·
responsibility. Filter like an asset inventory (by resource type, project, control, status).
Stale out-of-scope evidence is hidden by default. Per-resource configuration, the audit
trail (who/when), and time-out-of-compliance live on the Executive health view.
"""

from __future__ import annotations

import streamlit as st

from aegis.config import Config
from aegis.dashboard import catalog, data


def _rows(records: list[dict], first_seen: dict[str, dict], pnames: dict[str, str]) -> list[dict]:
    out = []
    for r in records:
        cid = r["control_id"]
        meta = catalog.control_meta(cid)
        rtype = r.get("resource_type", "")
        key = f"{cid}|{r['project']}|{r['region']}|{r['resource_id']}"
        out.append({
            "resource_type": catalog.type_label(rtype),
            "resource": pnames.get(r["resource_id"], r["resource_id"]),
            "project": pnames.get(r["project"], r["project"]),
            "region": r["region"],
            "control": cid,
            "framework": " · ".join(catalog.frameworks_for(cid)) or "—",
            "status": r["assessment"],
            "responsibility": "inherited" if meta.responsibility == "inherited" else "entity",
            "first_seen_run": first_seen.get(key, {}).get("first_run", "—"),
        })
    return sorted(out, key=lambda x: (x["resource_type"], x["resource"], x["control"]))


def render(config: Config, records: list[dict], first_seen: dict[str, dict],
           run_recon: dict | None, project_names: dict[str, str]) -> None:
    st.subheader("Operational System Inventory")
    st.caption("Every in-scope resource-check across both evidence collectors — the population an "
               "auditor samples from. Filter like an asset inventory; export to CSV. Per-resource "
               "configuration, the audit trail, and time-out-of-compliance are on Executive health.")
    if not records:
        st.info("No evidence indexed yet.")
        return

    ref = data.latest_collected(records)
    include_stale = st.checkbox("Include stale (out-of-scope) evidence", value=False)
    live = records if include_stale else [r for r in records
                                          if not data.is_stale(r.get("collected_at", ""), ref)]
    rows = _rows(live, first_seen, project_names)

    f = st.columns([1.4, 1.3, 1.3, 1.4, 1])
    rtypes = sorted({x["resource_type"] for x in rows})
    controls = sorted({x["control"] for x in rows})
    projects = sorted({x["project"] for x in rows})
    ft = f[0].multiselect("Resource type", rtypes, default=rtypes)
    fc = f[1].multiselect("Control", controls, default=controls)
    fp = f[2].multiselect("Project", projects, default=projects)
    fs_states = f[3].multiselect("Status", ["PASS", "FAIL", "UNKNOWN", "FINDING"],
                                 default=["PASS", "FAIL", "UNKNOWN", "FINDING"])
    resp = f[4].selectbox("Responsibility", ["all", "entity", "inherited"])

    view = [x for x in rows if x["resource_type"] in ft and x["control"] in fc
            and x["project"] in fp and x["status"] in fs_states
            and (resp == "all" or x["responsibility"] == resp)]

    c = st.columns(4)
    c[0].metric("Resource-checks", len(view))
    c[1].metric("Distinct resources", len({(x["resource_type"], x["resource"]) for x in view}))
    c[2].metric("Resource types", len({x["resource_type"] for x in view}))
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
