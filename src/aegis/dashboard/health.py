"""View A — executive control-health matrix + per-resource audit-trail drill-down.

Per evidence collector, a matrix: Element | FedRAMP-High / SOC 2 | Events | Status. Click
"Inspect" on a control to expand the resources NOT meeting it, each showing what the
resource is (Cloud SQL / Compute disk / config object), its name + project/region, how
long it has been out of compliance, WHO changed it and WHEN (Cloud Audit Admin Activity),
a live SHA-256 re-verification, and deep-links to the audit log (Logs Explorer) and the
evidence rows (BigQuery). Drill-downs are lazy — only an opened control fetches.
"""

from __future__ import annotations

from datetime import datetime, timezone

import streamlit as st

from aegis.config import Config
from aegis.dashboard import catalog, data

_COLOR = {"PASS": "#1a7f37", "FAIL": "#cf222e", "UNKNOWN": "#bf8700", "FINDING": "#bc4c00"}
_ORDER = {"FAIL": 0, "UNKNOWN": 1, "FINDING": 2, "PASS": 3}
_NONPASS = ("FAIL", "UNKNOWN", "FINDING")


def _pill(assessment: str) -> str:
    c = _COLOR.get(assessment, "#57606a")
    return (f"<span style='background:{c};color:#fff;padding:1px 8px;border-radius:10px;"
            f"font-size:12px;font-weight:600'>{assessment}</span>")


def _status_html(counts: dict) -> str:
    return " ".join(
        f"<span style='color:{_COLOR.get(s, '#57606a')};font-weight:600'>{n} {s}</span>"
        for s, n in sorted(counts.items(), key=lambda x: _ORDER.get(x[0], 9)))


def _overall(assessments: list[str]) -> str:
    for state in _NONPASS:
        if state in assessments:
            return state
    return "PASS"


def _age_str(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    h = seconds / 3600
    if h < 48:
        return f"{h:.1f}h"
    return f"{int(h // 24)}d {int(h % 24)}h"


def _dur(streak_start: str | None, now: datetime) -> str:
    if not streak_start:
        return "—"
    try:
        ts = datetime.fromisoformat(streak_start.replace("Z", "+00:00"))
        return _age_str((now - ts).total_seconds())
    except (ValueError, AttributeError):
        return "—"


def render(config: Config, records: list[dict], run_recon: dict | None,
           latest_run_age: float | None, durations: dict[str, str]) -> None:
    st.subheader("Executive control health")
    st.caption("Per evidence collector: each control's status at a glance. Inspect a control to "
               "see which resources are failing, who changed them, when, and for how long.")
    if not records:
        st.info("No evidence indexed yet. Run the collector, then refresh.")
        return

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
        rows = [r for r in rows if r["assessment"] in _NONPASS]

    k = data.kpi_summary(rows)
    c = st.columns(6)
    c[0].metric("Compliance", f"{k['compliance_pct']}%")
    c[1].metric("PASS", k["counts"]["PASS"])
    c[2].metric("FAIL", k["counts"]["FAIL"])
    c[3].metric("UNKNOWN", k["counts"]["UNKNOWN"])
    c[4].metric("FINDING", k["counts"]["FINDING"])
    c[5].metric("Latest run", _age_str(latest_run_age))
    if run_recon is not None:
        pbs = run_recon.get("population_by_source", {})
        st.caption(f"Run completeness: **{run_recon.get('_run_state', '—')}** · two-source "
                   f"population CAI {pbs.get('cai', '?')} vs list-API {pbs.get('list_api', '?')} "
                   f"(delta {run_recon.get('delta', 0)}). UNKNOWN = loss of visibility, never a "
                   "silent PASS.")
    st.divider()

    opened = st.session_state.setdefault("open_controls", set())
    now = datetime.now(timezone.utc)
    by_domain = data.group_controls_by_domain([r["control_id"] for r in rows])
    domain_no = {d: i + 1 for i, d in enumerate(by_domain)}
    for domain, control_ids in by_domain.items():
        st.markdown(f"### {domain_no[domain]}. {domain}")
        hdr = st.columns([3.2, 2, 1, 1.8, 0.9])
        for col, label in zip(hdr, ("Element", "FedRAMP-High / SOC 2", "Events", "Status", "")):
            col.markdown(f"**{label}**")
        for cid in sorted(control_ids):
            meta = catalog.control_meta(cid)
            crows = [r for r in rows if r["control_id"] == cid]
            counts = {}
            for r in crows:
                counts[r["assessment"]] = counts.get(r["assessment"], 0) + 1
            n_issues = sum(counts.get(s, 0) for s in _NONPASS)
            row = st.columns([3.2, 2, 1, 1.8, 0.9])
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
                    _render_control_detail(config, cid, crows, durations, now)


def _render_control_detail(config: Config, control_id: str, crows: list[dict],
                           durations: dict[str, str], now: datetime) -> None:
    meta = catalog.control_meta(control_id)
    st.markdown(f"**{control_id} — {meta.element}**  \n"
                f"<small>FedRAMP-High {meta.fedramp or '—'} · SOC 2 {meta.soc2 or '—'} · "
                f"{'inherited from GCP' if meta.responsibility == 'inherited' else 'entity-configured'}"
                f" · {meta.captured}</small>", unsafe_allow_html=True)

    # Failed resources first (they carry the audit trail).
    crows = sorted(crows, key=lambda r: _ORDER.get(r["assessment"], 9))
    with st.spinner(f"Re-verifying {len(crows)} record(s) + reading the audit trail…"):
        fetched = data.fetch_records_for(config, crows)

    by_res: dict[tuple, list[dict]] = {}
    for f in fetched:
        r = f["row"]
        by_res.setdefault((r["project"], r["region"], r["resource_id"]), []).append(f)

    for (project, region, rid), items in sorted(
            by_res.items(),
            key=lambda kv: _ORDER.get(_overall([i["row"]["assessment"] for i in kv[1]]), 9)):
        assessments = [i["row"]["assessment"] for i in items]
        overall = _overall(assessments)
        rtype = next((i["verify"]["record"].resource.type
                      for i in items if i["verify"]["record"]), "")
        dur = _dur(durations.get(f"{control_id}|{project}|{region}|{rid}"), now) \
            if overall in _NONPASS else "—"
        st.markdown(
            f"{_pill(overall)} **{rid}** &nbsp;<small style='color:#57606a'>"
            f"{catalog.type_label(rtype)} · {project}/{region}"
            f"{' · out of compliance ' + dur if overall in _NONPASS else ''}</small>",
            unsafe_allow_html=True)

        # Audit trail (who/when) — only for real resources not meeting the control.
        if overall in _NONPASS and rid not in ("*", ""):
            ev = data.audit_events(config, project=project, region=region,
                                   resource_id=rid, resource_type=rtype, limit=3)
            if ev["error"]:
                st.markdown(f"&nbsp;&nbsp;<small>Audit trail unavailable ({ev['error']})</small>",
                            unsafe_allow_html=True)
            elif ev["events"]:
                for e in ev["events"]:
                    st.markdown(f"&nbsp;&nbsp;<small>🛈 **{e['principal']}** · {e['method']} · "
                                f"{e['timestamp']}</small>", unsafe_allow_html=True)
            else:
                st.markdown("&nbsp;&nbsp;<small>No recent change events found.</small>",
                            unsafe_allow_html=True)
            ev_link = data.logs_explorer_link(project, ev["filter"])
            bq_sql = (f"SELECT run_id, assessment, collected_at, record_hash\n"
                      f"FROM `{config.project}.{config.dataset}.evidence`\n"
                      f"WHERE control_id='{control_id}' AND resource_id='{rid}'\n"
                      f"ORDER BY run_id DESC")
            st.markdown(f"&nbsp;&nbsp;[Audit log (Logs Explorer)]({ev_link}) · "
                        f"[Evidence history (BigQuery)]({data.bq_console_link(config.project, bq_sql)})")

        # Per-aspect current configuration + integrity.
        for it in items:
            v = it["verify"]
            rec = v["record"]
            if v["error"] or rec is None:
                st.markdown(f"&nbsp;&nbsp;⚠️ loss of visibility — {v['error']}")
                continue
            cfg = " · ".join(f"{lbl}: **{val}**" for lbl, val in catalog.render_config(rec.raw_observation))
            st.markdown(f"&nbsp;&nbsp;{_pill(rec.assessment)} {cfg or '—'}", unsafe_allow_html=True)
            with st.expander(f"Evidence & integrity — {rid} ({rec.source_endpoint})"):
                st.write(f"**Verdict:** {rec.assessment} — {rec.reason}")
                integ = "✅ hash verified" if v["hash_ok"] else "⛔ INTEGRITY FAILURE"
                st.write(f"**Integrity:** {integ} · stored `{(v['stored_hash'] or '')[:22]}…` "
                         f"vs recomputed `{(v['recomputed_hash'] or '')[:22]}…`")
                st.json(rec.raw_observation)
