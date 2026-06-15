"""View A — executive control health + per-resource drill-down.

Top: KPI header (compliance %, state counts, run-state, freshness). Middle: controls
grouped by the two evidence collectors, each with its catalog detail (element ·
FedRAMP/SOC2 · what's captured · verdict logic) and a status roll-up. Bottom: pick a
control to INSPECT → a per-resource table showing each resource's CURRENT configuration
and whether it meets the control, with live SHA-256 re-verification of every record.
"""

from __future__ import annotations


import streamlit as st

from aegis.config import Config
from aegis.dashboard import catalog, data

_COLOR = {"PASS": "#1a7f37", "FAIL": "#cf222e", "UNKNOWN": "#bf8700", "FINDING": "#bc4c00"}
_ORDER = {"FAIL": 0, "UNKNOWN": 1, "FINDING": 2, "PASS": 3}


def _pill(assessment: str) -> str:
    c = _COLOR.get(assessment, "#57606a")
    return (f"<span style='background:{c};color:#fff;padding:1px 8px;border-radius:10px;"
            f"font-size:12px;font-weight:600'>{assessment}</span>")


def _overall(assessments: list[str]) -> str:
    """Roll a resource/control's many aspect verdicts into one headline state."""
    for state in ("FAIL", "UNKNOWN", "FINDING"):
        if state in assessments:
            return state
    return "PASS"


def _age_str(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    h = seconds / 3600
    return f"{h:.1f}h" if h < 48 else f"{h / 24:.1f}d"


def render(config: Config, records: list[dict], run_recon: dict | None,
           latest_run_age: float | None) -> None:
    st.subheader("Executive control health")
    st.caption("Live compliance posture across the global GCP footprint. Indexed verdicts shown "
               "here; expand a control to re-verify each resource's evidence on the fly.")
    if not records:
        st.info("No evidence indexed yet. Run the collector, then refresh.")
        return

    # ---- Filters ----
    fcol = st.columns([1.2, 1.4, 1.6, 1])
    framework = fcol[0].selectbox("Framework", ["All", "FedRAMP-High", "SOC 2"])
    all_projects = sorted({r["project"] for r in records})
    projects = fcol[1].multiselect("Project", all_projects, default=all_projects)
    states = fcol[2].multiselect("Status", ["PASS", "FAIL", "UNKNOWN", "FINDING"],
                                 default=["PASS", "FAIL", "UNKNOWN", "FINDING"])
    only_issues = fcol[3].checkbox("Issues only", value=False)

    rows = [r for r in records if r["project"] in projects and r["assessment"] in states]
    if framework != "All":
        allowed = set(data.filter_by_framework([r["control_id"] for r in rows], framework))
        rows = [r for r in rows if r["control_id"] in allowed]
    if only_issues:
        rows = [r for r in rows if r["assessment"] in ("FAIL", "UNKNOWN", "FINDING")]

    # ---- KPI header (on the filtered set) ----
    k = data.kpi_summary(rows)
    state_label = (run_recon and run_recon.get("_run_state")) or "—"
    c = st.columns(6)
    c[0].metric("Compliance", f"{k['compliance_pct']}%")
    c[1].metric("PASS", k["counts"]["PASS"])
    c[2].metric("FAIL", k["counts"]["FAIL"])
    c[3].metric("UNKNOWN", k["counts"]["UNKNOWN"])
    c[4].metric("FINDING", k["counts"]["FINDING"])
    c[5].metric("Latest run", _age_str(latest_run_age))
    if run_recon is not None:
        delta = run_recon.get("delta", 0)
        pbs = run_recon.get("population_by_source", {})
        st.caption(f"Run completeness: **{state_label}** · two-source population "
                   f"CAI {pbs.get('cai', '?')} vs list-API {pbs.get('list_api', '?')} "
                   f"(delta {delta}). Reliability: UNKNOWN = loss of visibility, never a silent PASS.")

    st.divider()

    # ---- Controls grouped by the two evidence collectors ----
    by_domain = data.group_controls_by_domain([r["control_id"] for r in rows])
    for domain, control_ids in by_domain.items():
        st.markdown(f"### {domain}")
        for cid in sorted(control_ids):
            meta = catalog.control_meta(cid)
            crows = [r for r in rows if r["control_id"] == cid]
            overall = _overall([r["assessment"] for r in crows])
            counts = {}
            for r in crows:
                counts[r["assessment"]] = counts.get(r["assessment"], 0) + 1
            summary = " · ".join(f"{n} {s}" for s, n in sorted(counts.items(), key=lambda x: _ORDER.get(x[0], 9)))
            refs = " · ".join(x for x in (meta.fedramp and f"FedRAMP {meta.fedramp}",
                                          meta.soc2 and f"SOC2 {meta.soc2}") if x)
            st.markdown(
                f"{_pill(overall)} **{cid}** — {meta.element}<br>"
                f"<small style='color:#57606a'>{refs} · {len(crows)} resource-checks · {summary}</small>",
                unsafe_allow_html=True)

    st.divider()

    # ---- Drill-down: inspect one control's resources (lazy WORM fetch) ----
    st.markdown("### Inspect a control — per-resource configuration & status")
    inspectable = sorted({r["control_id"] for r in rows})
    if not inspectable:
        return
    chosen = st.selectbox("Control", inspectable,
                          format_func=lambda c: f"{c} — {catalog.control_meta(c).element[:60]}")
    _render_control_detail(config, chosen, [r for r in rows if r["control_id"] == chosen])


def _render_control_detail(config: Config, control_id: str, crows: list[dict]) -> None:
    meta = catalog.control_meta(control_id)
    st.markdown(f"**{control_id} — {meta.element}**")
    cols = st.columns(2)
    cols[0].markdown(f"**FedRAMP-High:** {meta.fedramp or '—'}  \n**SOC 2:** {meta.soc2 or '—'}  \n"
                     f"**Responsibility:** {'inherited from GCP' if meta.responsibility == 'inherited' else 'entity-configured'}")
    cols[1].markdown(f"**What's captured:** {meta.captured}  \n**Verdict logic:** {meta.verdict}")

    with st.spinner(f"Fetching and re-verifying {len(crows)} evidence record(s)…"):
        fetched = data.fetch_records_for(config, crows)

    # group by resource so a resource's several aspects (e.g. CP-9 posture/freshness/
    # retention) appear together.
    by_res: dict[tuple, list[dict]] = {}
    for f in fetched:
        r = f["row"]
        by_res.setdefault((r["project"], r["region"], r["resource_id"]), []).append(f)

    st.write(f"**{len(by_res)} resource(s)** in scope for {control_id}:")
    for (project, region, rid), items in sorted(by_res.items()):
        states = []
        for it in items:
            rec = it["verify"]["record"]
            states.append(rec.assessment if (rec and it["verify"]["hash_ok"]) else "UNKNOWN")
        overall = _overall(states)
        rtype = ""
        for it in items:
            if it["verify"]["record"]:
                rtype = it["verify"]["record"].resource.type
                break
        st.markdown(f"{_pill(overall)} **{rid}** &nbsp; <small style='color:#57606a'>"
                    f"{project}/{region}{(' · ' + rtype) if rtype else ''}</small>",
                    unsafe_allow_html=True)
        for it in items:
            v = it["verify"]
            rec = v["record"]
            if v["error"] or rec is None:
                st.markdown(f"&nbsp;&nbsp;⚠️ loss of visibility — {v['error']}")
                continue
            cfg = catalog.render_config(rec.raw_observation)
            line = " · ".join(f"{label}: **{val}**" for label, val in cfg) or "—"
            integ = "✅ hash verified" if v["hash_ok"] else "⛔ INTEGRITY FAILURE"
            st.markdown(f"&nbsp;&nbsp;{_pill(rec.assessment)} {line}", unsafe_allow_html=True)
            with st.expander(f"Evidence & integrity — {rid} ({rec.source_endpoint})"):
                st.write(f"**Verdict:** {rec.assessment} — {rec.reason}")
                st.write(f"**Integrity:** {integ}  ·  stored `{(v['stored_hash'] or '')[:22]}…`  "
                         f"vs recomputed `{(v['recomputed_hash'] or '')[:22]}…`")
                st.json(rec.raw_observation)
