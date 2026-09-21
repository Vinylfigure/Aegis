"""View B — auditor sampling: completeness + accuracy, with the change record per sample.

The auditor filters (control / framework / project / resource type / status / date), picks a
sample size, and pulls N records. We show the run's **completeness** (two-source population),
the sample's **accuracy** (re-perform each record's SHA-256 vs the immutable WORM object), and
for each sampled record the **change**: previous value → new value, when, and who. The exact
SQL + a BigQuery deep-link are shown for re-performance.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import streamlit as st

from aegis.config import Config
from aegis.dashboard import catalog, data

_ACCURACY_HELP = (
    "Accuracy = does each evidence row faithfully match its source? For every sampled record "
    "we re-download the immutable WORM object and RECOMPUTE its SHA-256 over "
    "raw_observation + endpoint + timestamp, then compare to the stored hash. A match proves "
    "the row was not altered or backfilled (re-performance)."
)
_COMPLETENESS_HELP = (
    "Completeness = did we capture the WHOLE in-scope population? Each run independently "
    "enumerates resources two ways — Cloud Asset Inventory and per-service list APIs — and "
    "reconciles them. Agreement (delta 0) plus no uncovered project/region means nothing was "
    "missed; a non-zero delta is a named gap and fails the run."
)


def render(config: Config, records: list[dict]) -> None:
    st.subheader("Auditor sampling — completeness & accuracy")
    st.caption("Sample any project/control/resource/time window. We re-perform each record's hash "
               "against the immutable WORM object, prove the population was pulled in full, and "
               "show who changed what, when.")
    with st.expander("How accuracy & completeness are evaluated"):
        st.markdown(f"**Accuracy.** {_ACCURACY_HELP}")
        st.markdown(f"**Completeness.** {_COMPLETENESS_HELP}")

    controls = sorted({r["control_id"] for r in records})
    projs = sorted({r["project"] for r in records})
    types = sorted({r.get("resource_type", "") for r in records if r.get("resource_type")})

    # ---- filters (mirror Executive health / OSI) ----
    f1 = st.columns([1, 1, 1.2, 1.2])
    framework = f1[0].selectbox("Framework", ["All", "FedRAMP-High", "SOC 2"])
    fw_controls = controls if framework == "All" else data.filter_by_framework(controls, framework)
    control = f1[1].selectbox("Control", ["(any)"] + fw_controls)
    project = f1[2].selectbox("Project", ["(any)"] + projs)
    rtype = f1[3].selectbox("Resource type", ["(any)"] + types, format_func=catalog.type_label)
    f2 = st.columns([1, 1, 1, 1, 1])
    today = datetime.now(UTC).date()
    d_from = f2[0].date_input("From", value=today - timedelta(days=30))
    d_to = f2[1].date_input("To", value=today)
    status = f2[2].selectbox("Status", ["(any)", "PASS", "FAIL", "UNKNOWN", "FINDING"])
    n = f2[3].slider("Sample size", 1, 50, 10)
    order = f2[4].selectbox("Selection", ["random", "recent"])

    kw = {
        "control_id": None if control == "(any)" else control,
        "project": None if project == "(any)" else project,
        "resource_type": None if rtype == "(any)" else rtype,
        "assessment": None if status == "(any)" else status,
        "start": f"{d_from}T00:00:00Z", "end": f"{d_to}T23:59:59Z", "limit": n, "order": order,
    }
    sql_text = data.sample_sql_text(
        config, control_id=kw["control_id"], project=kw["project"],
        resource_type=kw["resource_type"], assessment=kw["assessment"],
        start=kw["start"], end=kw["end"], limit=n, order=order)
    with st.expander("Query used (re-perform this yourself)"):
        st.code(sql_text, language="sql")
        st.markdown(f"[Open in BigQuery console]({data.bq_console_link(config.project, sql_text)})")

    if not st.button("Pull sample & verify", type="primary"):
        return

    candidates = data.sample_candidates(config, **kw)
    if not candidates:
        st.warning("No records match that window/filter.")
        return

    # ---- ACCURACY ----
    with st.spinner(f"Re-verifying {len(candidates)} record(s) against WORM…"):
        fetched = data.fetch_records_for(config, candidates)
    verified = sum(1 for f in fetched if f["verify"]["hash_ok"])
    mismatches = [f for f in fetched if not f["verify"]["hash_ok"]]
    st.markdown("#### Accuracy", help=_ACCURACY_HELP)
    a, b = st.columns(2)
    a.metric("Hashes re-verified", f"{verified}/{len(fetched)}", help=_ACCURACY_HELP)
    b.metric("Integrity failures", len(mismatches),
             delta=None if not mismatches else "investigate", delta_color="inverse")
    if mismatches:
        st.error("Recomputed SHA-256 did not match the stored hash — potential tampering/backfill:")
        st.dataframe([{**m["row"], "error": m["verify"]["error"]} for m in mismatches],
                     width="stretch")
    else:
        st.success("Every sampled record re-performed: recomputed SHA-256 == stored hash.")

    # ---- COMPLETENESS ----
    latest = max({c["run_id"] for c in candidates})
    recon = data.load_run_object(config, latest, "reconciliation")
    st.markdown("#### Completeness", help=_COMPLETENESS_HELP)
    if not recon:
        st.info(f"No reconciliation object for run {latest} (or read denied).")
    else:
        pbs = recon.get("population_by_source", {})
        cc = st.columns(3)
        cc[0].metric("CAI population", pbs.get("cai", "?"))
        cc[1].metric("List-API population", pbs.get("list_api", "?"))
        cc[2].metric("Unaccounted (delta)", recon.get("delta", 0), delta_color="inverse")
        st.caption(f"Two independent enumerations of run `{latest}`; coverage boundary: "
                   f"{', '.join(recon.get('coverage_boundary', [])) or '—'}.")

    # ---- the sampled records: who/when + what changed ----
    st.markdown("#### Sampled records — change detail")
    for f in fetched:
        rec = f["verify"]["record"]
        row = f["row"]
        rid, rtype_ = row["resource_id"], row.get("resource_type", "")
        head = (f"{catalog.type_label(rtype_)} · {rid} · {row['control_id']} · "
                f"{row['project']}/{row['region']}")
        with st.expander(head):
            if f["verify"]["error"] or rec is None:
                st.markdown(f"⚠️ loss of visibility — {f['verify']['error']}")
                continue
            integ = "✅ hash verified" if f["verify"]["hash_ok"] else "⛔ INTEGRITY FAILURE"
            st.write(f"**Verdict:** {rec.assessment} — {rec.reason}  ·  {integ}")
            # who / when
            ev = data.audit_events(config, project=row["project"], region=row["region"],
                                   resource_id=rid, resource_type=rtype_, limit=3)
            if ev["error"]:
                st.markdown(f"<small>Audit trail unavailable ({ev['error']})</small>",
                            unsafe_allow_html=True)
            elif ev["events"]:
                for e in ev["events"]:
                    st.markdown(f"<small>🛈 **{e['principal']}** · {e['method']} · "
                                f"{e['timestamp']}</small>", unsafe_allow_html=True)
            # what changed
            prior = data.previous_run_configs(config, control_id=row["control_id"],
                                              project=row["project"], region=row["region"],
                                              resource_id=rid)
            diffs = [{"field": lab, "previous": old, "new": new}
                     for lab, old, new in data.config_diff(
                         prior.get(rec.source_endpoint, {}), rec.raw_observation)]
            if diffs:
                st.markdown("**What changed (previous → new)**")
                st.dataframe(diffs, width="stretch", hide_index=True)
            st.markdown("**Current configuration**")
            st.write({lbl: val for lbl, val in catalog.render_config(rec.raw_observation)})
