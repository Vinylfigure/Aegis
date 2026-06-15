"""View A — executive control-health matrix + per-resource audit-trail drill-down.

Per evidence collector, a clean matrix: Element | FedRAMP-High / SOC 2 | Events | Status.
Search/filter controls; click "Inspect" to expand a control. Each affected resource is its
own collapsed sub-expander (status · what it is · name · time-out-of-compliance); opening it
shows, in order: WHO changed it + WHEN + WHAT changed (previous → new), the current
configuration, an integrity line, and deep-links to the audit log and evidence history.
Stale (out-of-scope) evidence is hidden by default. Drill-downs are lazy.
"""

from __future__ import annotations

from datetime import datetime, timezone

import streamlit as st

from aegis.config import Config
from aegis.dashboard import catalog, data

_COLOR = {"PASS": "#1a7f37", "FAIL": "#cf222e", "UNKNOWN": "#bf8700", "FINDING": "#bc4c00"}
_ORDER = {"FAIL": 0, "UNKNOWN": 1, "FINDING": 2, "PASS": 3}
_NONPASS = ("FAIL", "UNKNOWN", "FINDING")


def _pill(a: str) -> str:
    c = _COLOR.get(a, "#57606a")
    return (f"<span style='background:{c};color:#fff;padding:1px 8px;border-radius:10px;"
            f"font-size:12px;font-weight:600'>{a}</span>")


def _status_html(counts: dict) -> str:
    return " · ".join(
        f"<span style='color:{_COLOR.get(s, '#57606a')};font-weight:600'>{n} {s}</span>"
        for s, n in sorted(counts.items(), key=lambda x: _ORDER.get(x[0], 9)))


def _overall(states: list[str]) -> str:
    for s in _NONPASS:
        if s in states:
            return s
    return "PASS"


def _age_str(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    h = seconds / 3600
    return f"{h:.1f}h" if h < 48 else f"{int(h // 24)}d {int(h % 24)}h"


def _dur(streak_start: str | None, now: datetime) -> str:
    if not streak_start:
        return "—"
    try:
        return _age_str((now - datetime.fromisoformat(streak_start.replace("Z", "+00:00")))
                        .total_seconds())
    except (ValueError, AttributeError):
        return "—"


def render(config: Config, records: list[dict], run_recon: dict | None,
           latest_run_age: float | None, durations: dict[str, str],
           project_names: dict[str, str]) -> None:
    st.subheader("Executive control health")
    st.caption("Compliance posture across the global GCP footprint, per evidence collector. "
               "Inspect a control to see which resources are failing, who changed them, when, "
               "what changed, and for how long.")
    if not records:
        st.info("No evidence indexed yet. Run the collector, then refresh.")
        return

    now = datetime.now(timezone.utc)

    # ---- filters ----
    r1 = st.columns([2, 1.2, 1.4, 1.4])
    search = r1[0].text_input("Search control / element", placeholder="e.g. AU-2, retention, backup")
    framework = r1[1].selectbox("Framework", ["All", "FedRAMP-High", "SOC 2"])
    all_projects = sorted({r["project"] for r in records})
    projects = r1[2].multiselect("Project", all_projects, default=all_projects)
    all_types = sorted({r.get("resource_type", "") for r in records if r.get("resource_type")})
    rtypes = r1[3].multiselect("Resource type", all_types,
                               format_func=catalog.type_label)
    r2 = st.columns([2, 1, 1])
    states = r2[0].multiselect("Status", ["PASS", "FAIL", "UNKNOWN", "FINDING"],
                               default=["PASS", "FAIL", "UNKNOWN", "FINDING"])
    only_issues = r2[1].checkbox("Issues only", value=False)
    include_stale = r2[2].checkbox("Include stale", value=False,
                                   help="Show out-of-scope evidence from older runs that is no "
                                        "longer collected (older than the freshness window).")

    rows = list(records)
    n_total = len(rows)
    ref = data.latest_collected(records)
    if not include_stale:
        rows = [r for r in rows if not data.is_stale(r.get("collected_at", ""), ref)]
    n_stale_hidden = n_total - len(rows)
    rows = [r for r in rows if r["project"] in projects and r["assessment"] in states]
    if rtypes:
        rows = [r for r in rows if r.get("resource_type") in rtypes]
    if framework != "All":
        allowed = set(data.filter_by_framework([r["control_id"] for r in rows], framework))
        rows = [r for r in rows if r["control_id"] in allowed]
    if only_issues:
        rows = [r for r in rows if r["assessment"] in _NONPASS]
    if search:
        q = search.lower()
        rows = [r for r in rows
                if q in r["control_id"].lower() or q in catalog.control_meta(r["control_id"]).element.lower()]

    # ---- KPI header ----
    k = data.kpi_summary(rows)
    c = st.columns(6)
    c[0].metric("Compliance", f"{k['compliance_pct']}%")
    c[1].metric("PASS", k["counts"]["PASS"])
    c[2].metric("FAIL", k["counts"]["FAIL"])
    c[3].metric("UNKNOWN", k["counts"]["UNKNOWN"])
    c[4].metric("FINDING", k["counts"]["FINDING"])
    c[5].metric("Latest run", _age_str(latest_run_age))
    cap = ""
    if run_recon is not None:
        pbs = run_recon.get("population_by_source", {})
        cap = (f"Run completeness: **{run_recon.get('_run_state', '—')}** · two-source population "
               f"CAI {pbs.get('cai', '?')} vs list-API {pbs.get('list_api', '?')} "
               f"(delta {run_recon.get('delta', 0)}). ")
    if n_stale_hidden and not include_stale:
        cap += f"{n_stale_hidden} stale out-of-scope check(s) hidden."
    if cap:
        st.caption(cap)
    st.divider()

    opened = st.session_state.setdefault("open_controls", set())
    by_domain = data.group_controls_by_domain([r["control_id"] for r in rows])
    for i, (domain, control_ids) in enumerate(by_domain.items(), 1):
        st.markdown(f"### {i}. {domain}")
        hdr = st.columns([3.4, 1.9, 0.8, 1.8, 0.9])
        for col, label in zip(hdr, ("Element", "FedRAMP-High / SOC 2", "Events", "Status", "")):
            col.markdown(f"**{label}**")
        for cid in sorted(control_ids):
            meta = catalog.control_meta(cid)
            crows = [r for r in rows if r["control_id"] == cid]
            counts = {}
            for r in crows:
                counts[r["assessment"]] = counts.get(r["assessment"], 0) + 1
            n_issues = sum(counts.get(s, 0) for s in _NONPASS)
            row = st.columns([3.4, 1.9, 0.8, 1.8, 0.9])
            row[0].markdown(f"{_pill(_overall([r['assessment'] for r in crows]))} {meta.element}",
                            unsafe_allow_html=True)
            row[1].markdown(f"<small>{meta.fedramp or '—'} / {meta.soc2 or '—'}</small>",
                            unsafe_allow_html=True)
            row[2].markdown(f"{n_issues}" if n_issues else "—")
            row[3].markdown(f"<small>{_status_html(counts)}</small>", unsafe_allow_html=True)
            is_open = cid in opened
            if row[4].button("Hide" if is_open else "Inspect", key=f"insp_{cid}"):
                opened.discard(cid) if is_open else opened.add(cid)
                st.rerun()
            if cid in opened:
                with st.container(border=True):
                    _detail(config, cid, crows, durations, project_names, now)


def _detail(config: Config, control_id: str, crows: list[dict], durations: dict[str, str],
            pnames: dict[str, str], now: datetime) -> None:
    meta = catalog.control_meta(control_id)
    st.markdown(
        f"**{control_id} — {meta.element}**  \n<small>FedRAMP-High {meta.fedramp or '—'} · "
        f"SOC 2 {meta.soc2 or '—'} · "
        f"{'inherited from GCP' if meta.responsibility == 'inherited' else 'entity-configured'} · "
        f"{meta.captured}</small>", unsafe_allow_html=True)

    with st.spinner("Re-verifying evidence…"):
        fetched = data.fetch_records_for(config, sorted(
            crows, key=lambda r: _ORDER.get(r["assessment"], 9)))
    by_res: dict[tuple, list[dict]] = {}
    for f in fetched:
        r = f["row"]
        by_res.setdefault((r["project"], r["region"], r["resource_id"]), []).append(f)

    for (project, region, rid), items in sorted(
            by_res.items(),
            key=lambda kv: _ORDER.get(_overall([i["row"]["assessment"] for i in kv[1]]), 9)):
        overall = _overall([i["row"]["assessment"] for i in items])
        rtype = next((i["row"].get("resource_type") or
                      (i["verify"]["record"].resource.type if i["verify"]["record"] else "")
                      for i in items), "")
        name = pnames.get(rid, rid)
        dur = _dur(durations.get(f"{control_id}|{project}|{region}|{rid}"), now) \
            if overall in _NONPASS else ""
        label = (f"{overall}  ·  {catalog.type_label(rtype)}  ·  {name}"
                 + (f"  ·  out of compliance {dur}" if dur else ""))
        with st.expander(label, expanded=(overall in _NONPASS)):
            st.markdown(f"{_pill(overall)} **{name}** "
                        f"<small style='color:#57606a'>{project}/{region}</small>",
                        unsafe_allow_html=True)
            if overall in _NONPASS and rid not in ("*", ""):
                _change_section(config, control_id, project, region, rid, rtype, items, now)
            _config_section(items)


def _change_section(config, control_id, project, region, rid, rtype, items, now) -> None:
    # WHO / WHEN (audit log)
    ev = data.audit_events(config, project=project, region=region, resource_id=rid,
                           resource_type=rtype, limit=3)
    st.markdown("**Change — who & when**")
    if ev["error"]:
        st.markdown(f"<small>Audit trail unavailable ({ev['error']})</small>",
                    unsafe_allow_html=True)
    elif ev["events"]:
        for e in ev["events"]:
            st.markdown(f"<small>🛈 **{e['principal']}** · {e['method']} · {e['timestamp']}</small>",
                        unsafe_allow_html=True)
    else:
        st.markdown("<small>No recent change events found.</small>", unsafe_allow_html=True)

    # WHAT changed (previous → new), matched per aspect by source_endpoint
    prior = data.previous_run_configs(config, control_id=control_id, project=project,
                                      region=region, resource_id=rid)
    diffs = []
    for it in items:
        rec = it["verify"]["record"]
        if rec is None:
            continue
        for label, old, new in data.config_diff(prior.get(rec.source_endpoint, {}),
                                                 rec.raw_observation):
            diffs.append({"field": label, "previous": old, "new": new})
    if diffs:
        st.markdown("**What changed (previous → new)**")
        st.dataframe(diffs, width="stretch", hide_index=True)
    elif prior:
        st.markdown("<small>No material configuration change vs the prior run.</small>",
                    unsafe_allow_html=True)
    else:
        st.markdown("<small>No prior evidence to diff (first observation).</small>",
                    unsafe_allow_html=True)

    ev_link = data.logs_explorer_link(project, ev["filter"])
    bq_sql = (f"SELECT run_id, assessment, collected_at, record_hash\n"
              f"FROM `{config.project}.{config.dataset}.evidence`\n"
              f"WHERE control_id='{control_id}' AND resource_id='{rid}'\nORDER BY run_id DESC")
    st.markdown(f"[Audit log (Logs Explorer)]({ev_link}) · "
                f"[Evidence history (BigQuery)]({data.bq_console_link(config.project, bq_sql)})")


def _config_section(items: list[dict]) -> None:
    st.markdown("**Current configuration**")
    for it in items:
        v = it["verify"]
        rec = v["record"]
        if v["error"] or rec is None:
            st.markdown(f"⚠️ loss of visibility — {v['error']}")
            continue
        cfg = " · ".join(f"{lbl}: **{val}**" for lbl, val in catalog.render_config(rec.raw_observation))
        st.markdown(f"{_pill(rec.assessment)} {cfg or '—'} "
                    f"<small style='color:#57606a'>— {rec.reason}</small>", unsafe_allow_html=True)
        integ = "✅ hash verified" if v["hash_ok"] else "⛔ INTEGRITY FAILURE"
        with st.expander(f"Integrity & raw evidence ({rec.source_endpoint})"):
            st.write(f"{integ} · stored `{(v['stored_hash'] or '')[:22]}…` vs recomputed "
                     f"`{(v['recomputed_hash'] or '')[:22]}…`")
            st.json(rec.raw_observation)
