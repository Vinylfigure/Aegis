"""Streamlit entrypoint — read-only Aegis auditor dashboard (PRD §8).

Sidebar nav over three views (Control health, Auditor sampling, OSI). All GCP I/O
lives in `data.py`; this module only orchestrates and caches NAVIGATION reads.
The sampling view's hash re-verification is deliberately NOT cached (every audit
sample re-performs the SHA-256 live).
"""

from __future__ import annotations

import streamlit as st

from aegis.config import load_config
from aegis.dashboard import data, health, osi, sampling


# Cached NAVIGATION reads (index/config only — safe to cache). `_config` is
# underscore-prefixed so Streamlit does not try to hash the dataclass.
@st.cache_data(ttl=300)
def _latest(_config):
    return data.latest_assessments(_config)


@st.cache_data(ttl=300)
def _previous(_config):
    return data.previous_assessments(_config)


@st.cache_data(ttl=600)
def _runs(_config):
    return data.runs_index(_config)


def main() -> None:
    st.set_page_config(page_title="Aegis — Auditor Dashboard", layout="wide")
    config = load_config()

    st.sidebar.title("Aegis")
    st.sidebar.caption("Read-only compliance evidence")
    st.sidebar.write(f"**Project:** {config.project or '—'}")
    st.sidebar.write(f"**Dataset:** {config.dataset or '—'}")
    st.sidebar.write(f"**Evidence bucket:** {config.evidence_bucket or '—'}")
    if st.sidebar.button("Refresh (clear cache)"):
        st.cache_data.clear()
    view = st.sidebar.radio("View", ["Control health", "Auditor sampling", "Operational inventory"])

    if not (config.project and config.dataset and config.evidence_bucket):
        st.error("Set AEGIS_PROJECT, AEGIS_DATASET and AEGIS_EVIDENCE_BUCKET.")
        return

    try:
        rows = _latest(config)
    except Exception as exc:  # noqa: BLE001 — surface BQ errors, never a blank PASS
        st.error(f"Could not read the evidence index: {exc}")
        return

    controls = sorted({r["control_id"] for r in rows})
    runs = _runs(config)
    latest_run = runs[0]["run_id"] if runs else None

    if view == "Control health":
        health.render(config, rows, _previous(config))
    elif view == "Auditor sampling":
        sampling.render(config, runs, controls)
    else:
        osi.render(config, rows, latest_run)


if __name__ == "__main__":
    main()
