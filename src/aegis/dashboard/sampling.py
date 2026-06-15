"""View B — auditor sampling: completeness + accuracy over a date range.

The auditor picks a date range, control/project, and a sample size N. Aegis pulls N
records (random by default — the defensible pick), shows the **completeness** of the
run (two-source population, gaps) and the **accuracy** of the sample (re-performs each
record's SHA-256 against the WORM object), and exposes the exact **SQL** + a one-click
**BigQuery** deep-link. Completeness = we pulled the whole in-scope population; accuracy
= each row matches its immutable source.
"""

from __future__ import annotations

from datetime import date, timedelta

import streamlit as st

from aegis.config import Config
from aegis.dashboard import data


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


def render(config: Config, runs: list[dict], controls: list[str]) -> None:
    st.subheader("Auditor sampling — completeness & accuracy")
    st.caption("Sample any project/control/time window. We re-perform each record's hash against "
               "the immutable WORM object and prove the population was pulled in full.")
    with st.expander("How accuracy & completeness are evaluated"):
        st.markdown(f"**Accuracy.** {_ACCURACY_HELP}")
        st.markdown(f"**Completeness.** {_COMPLETENESS_HELP}")

    # ---- sample controls ----
    today = date.today()
    default_from = today - timedelta(days=30)
    c = st.columns([1, 1, 1.3, 1.3, 1])
    d_from = c[0].date_input("From", value=default_from)
    d_to = c[1].date_input("To", value=today)
    control = c[2].selectbox("Control", ["(any)"] + controls)
    project = c[3].text_input("Project (optional)") or None
    n = c[4].slider("Sample size", 1, 100, 10)
    order = st.radio("Selection", ["random", "recent"], horizontal=True,
                     help="Random is the statistically defensible auditor sample.")

    start = f"{d_from}T00:00:00Z"
    end = f"{d_to}T23:59:59Z"
    cid = None if control == "(any)" else control
    sql_text = data.sample_sql_text(config, control_id=cid, project=project,
                                    start=start, end=end, limit=n, order=order)

    with st.expander("Query used (re-perform this yourself)"):
        st.code(sql_text, language="sql")
        st.markdown(f"[Open in BigQuery console]({data.bq_console_link(config.project, sql_text)})")

    if not st.button("Pull sample & verify", type="primary"):
        return

    candidates = data.sample_candidates(config, control_id=cid, project=project,
                                        start=start, end=end, limit=n, order=order)
    if not candidates:
        st.warning("No records match that window/filter.")
        return

    # ---- ACCURACY: re-perform the hash of every sampled record ----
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
        st.error("Records whose recomputed SHA-256 did not match the stored hash — "
                 "potential tampering/backfill:")
        st.dataframe([{**m["row"], "error": m["verify"]["error"]} for m in mismatches],
                     width="stretch")
    else:
        st.success("Every sampled record re-performed: recomputed SHA-256 == stored hash. "
                   "Evidence is accurate and untampered.")

    # ---- COMPLETENESS: did we pull the whole population for the covered run? ----
    run_ids = sorted({c["run_id"] for c in candidates})
    latest = run_ids[-1]
    recon = data.load_run_object(config, latest, "reconciliation")
    st.markdown("#### Completeness", help=_COMPLETENESS_HELP)
    if not recon:
        st.info(f"No reconciliation object for run {latest} (or read denied).")
    else:
        pbs = recon.get("population_by_source", {})
        delta = recon.get("delta", 0)
        gaps = [f for f in recon.get("unenrolled_findings", [])
                if f.get("finding") in ("project_uncovered", "region_uncovered")]
        cc = st.columns(3)
        cc[0].metric("CAI population", pbs.get("cai", "?"))
        cc[1].metric("List-API population", pbs.get("list_api", "?"))
        cc[2].metric("Unaccounted (delta)", delta, delta_color="inverse")
        st.caption(f"Two independent enumerations of run `{latest}`. Agreement (delta 0) "
                   f"demonstrates completeness; coverage boundary: "
                   f"{', '.join(recon.get('coverage_boundary', [])) or '—'}.")
        if gaps:
            st.warning("Population gaps (uncovered project/region) in this run:")
            st.json(gaps)

    # ---- the sampled records (navigation columns only) ----
    with st.expander(f"Sampled records ({len(candidates)})"):
        st.dataframe(candidates, width="stretch")
