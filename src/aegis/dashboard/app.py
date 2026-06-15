"""Streamlit entrypoint — read-only Aegis auditor dashboard (PRD §8).

Sidebar nav over four views (Executive health, Auditor sampling, Operational inventory,
Coverage & discovery). All GCP I/O lives in `data.py`; this module orchestrates and
caches NAVIGATION reads only. The sampling/drill-down hash re-verification is never
cached (every audit pull re-performs the SHA-256 live).
"""

from __future__ import annotations

from datetime import datetime, timezone

import streamlit as st

from aegis.config import load_config
from aegis.dashboard import data, discovery, health, osi, sampling


@st.cache_data(ttl=300)
def _records(_config):
    return data.latest_records(_config)


@st.cache_data(ttl=600)
def _runs(_config):
    return data.runs_index(_config)


@st.cache_data(ttl=600)
def _first_seen(_config):
    return data.first_seen(_config)


@st.cache_data(ttl=300)
def _recon(_config, run_id):
    return data.load_run_object(_config, run_id, "reconciliation")


@st.cache_data(ttl=300)
def _durations(_config):
    return data.compliance_duration(_config)


@st.cache_data(ttl=900)
def _project_names(_config, projects):
    return {p: data.project_display(p) for p in projects}


def _run_state(recon: dict | None, records: list[dict]) -> str:
    if recon is None:
        return "—"
    gaps = sum(1 for f in recon.get("unenrolled_findings", [])
               if f.get("finding") in ("project_uncovered", "region_uncovered"))
    if recon.get("delta", 0) > 0 or gaps > 0:
        return "incomplete"
    if any(r.get("assessment") == "UNKNOWN" for r in records):
        return "partial"
    return "complete"


def _age_seconds(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        return (datetime.now(timezone.utc)
                - datetime.fromisoformat(ts.replace("Z", "+00:00"))).total_seconds()
    except (ValueError, AttributeError):
        return None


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
    view = st.sidebar.radio(
        "View",
        ["Executive health", "Auditor sampling", "Operational inventory", "Coverage & discovery"],
    )

    if not (config.project and config.dataset and config.evidence_bucket):
        st.error("Set AEGIS_PROJECT, AEGIS_DATASET and AEGIS_EVIDENCE_BUCKET.")
        return

    try:
        records = _records(config)
    except Exception as exc:  # noqa: BLE001 — surface BQ errors, never a blank PASS
        st.error(f"Could not read the evidence index: {exc}")
        return

    runs = _runs(config)
    latest_run = runs[0]["run_id"] if runs else None
    latest_age = _age_seconds(runs[0]["ended"]) if runs else None
    recon = _recon(config, latest_run) if latest_run else None
    if recon is not None:
        recon = {**recon, "_run_state": _run_state(recon, records)}

    pnames = _project_names(config, tuple(sorted({r["project"] for r in records})))

    if view == "Executive health":
        health.render(config, records, recon, latest_age, _durations(config), pnames)
    elif view == "Auditor sampling":
        sampling.render(config, runs, records)
    elif view == "Operational inventory":
        osi.render(config, records, _first_seen(config), recon, pnames)
    else:
        discovery.render(config, records, _first_seen(config), recon, latest_run)


if __name__ == "__main__":
    main()
