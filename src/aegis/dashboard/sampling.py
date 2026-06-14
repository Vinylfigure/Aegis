"""View B — auditor sampling with on-the-fly hash re-verification.

The candidate table is BigQuery NAVIGATION — no verdict column. The auditor picks
a record and clicks "Pull & verify": the dashboard downloads the actual WORM object
from GCS and RE-VERIFIES its SHA-256 live. The verdict is shown ONLY after the
integrity check passes; a mismatch raises a tamper banner and suppresses it.
"""

from __future__ import annotations

import streamlit as st

from aegis.config import Config
from aegis.dashboard import data


def render(config: Config, runs: list[dict], controls: list[str]) -> None:
    st.subheader("Auditor sampling — re-perform the evidence")
    st.caption(
        "BigQuery is navigation only. Pull the immutable WORM object from GCS and "
        "recompute its SHA-256 — the verdict shows only after integrity passes."
    )

    c1, c2, c3 = st.columns(3)
    control = c1.selectbox("Control", ["(any)"] + controls)
    run_ids = [r["run_id"] for r in runs]
    run_id = c2.selectbox("Run", ["(any)"] + run_ids)
    project = c3.text_input("Project (optional)") or None

    candidates = data.sample_candidates(
        config,
        control_id=None if control == "(any)" else control,
        project=project,
        run_id=None if run_id == "(any)" else run_id,
    )
    st.write(f"{len(candidates)} candidate record(s) — navigation columns only:")
    st.dataframe(
        [
            {k: c[k] for k in ("run_id", "control_id", "project", "region",
                               "resource_id", "collected_at", "record_hash")}
            for c in candidates
        ],
        use_container_width=True,
    )

    # Bucket Lock / WORM posture panel.
    lock = data.bucket_lock_state(config)
    with st.expander("Evidence bucket WORM posture", expanded=False):
        if lock["error"]:
            st.warning(f"Could not read bucket state: {lock['error']}")
        else:
            st.write(
                {
                    "retention_days": round(lock["retention_seconds"] / 86400, 2),
                    "retention_locked": lock["retention_locked"],
                    "versioning": lock["versioning"],
                }
            )

    if not candidates:
        return

    options = {f"{c['control_id']} · {c['resource_id']} · {c['record_hash'][:18]}…": c
               for c in candidates}
    chosen = st.selectbox("Select a record to sample", list(options))
    if st.button("Pull & verify sample", type="primary"):
        row = options[chosen]
        result = data.fetch_and_verify(config, data.object_key(row))
        if result["error"]:
            st.error(f"Loss of visibility — could not retrieve/parse object: {result['error']}")
            return
        cols = st.columns(2)
        cols[0].metric("Stored hash", result["stored_hash"][:22] + "…")
        cols[1].metric("Recomputed hash", result["recomputed_hash"][:22] + "…")
        if not result["hash_ok"]:
            st.error("⛔ INTEGRITY FAILURE — recomputed hash ≠ stored hash. "
                     "Record altered; verdict suppressed.")
            return
        st.success("✅ Integrity verified — SHA-256 re-performed live over "
                   "raw_observation + endpoint + timestamp.")
        rec = result["record"]
        st.write({"assessment": rec.assessment, "control_id": rec.control_id,
                  "resource": rec.resource.id, "reason": rec.reason,
                  "object_generation": result["generation"]})
        with st.expander("raw_observation (the evidence)"):
            st.json(rec.raw_observation)
