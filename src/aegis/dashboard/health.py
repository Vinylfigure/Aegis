"""View A — control-health grid (CISO-facing). Tiles flip with alerts.

The shown assessment is the BigQuery-INDEXED value, explicitly labelled
"re-verify on sample" — an unverified index value is never presented as an audited
verdict (that happens on the sampling view, after a live hash re-perform).
"""

from __future__ import annotations

from datetime import datetime, timezone

import streamlit as st

from aegis.config import Config
from aegis.dashboard import data

_COLOR = {"PASS": "#1a7f37", "FAIL": "#cf222e", "UNKNOWN": "#bf8700", "FINDING": "#bc4c00"}
_LABEL = {"UNKNOWN": "UNKNOWN · loss of visibility", "FINDING": "FINDING · unenrolled"}


def _age_str(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    h = seconds / 3600
    return f"{h:.1f}h" if h < 48 else f"{h / 24:.1f}d"


def render(config: Config, rows: list[dict], prev_state: dict[str, str]) -> None:
    st.subheader("Control health")
    st.caption(
        "Per-control × scope, latest **indexed** assessment — re-verify any cell on the "
        "Auditor sampling tab. UNKNOWN = loss of visibility (amber), never silent PASS."
    )
    if not rows:
        st.info("No evidence indexed yet. Run the collector, then refresh.")
        return

    now = datetime.now(timezone.utc)
    tiles = data.build_grid(rows, now=now, prev_state=prev_state)

    n_fail = sum(1 for t in tiles if t["assessment"] == "FAIL")
    n_unknown = sum(1 for t in tiles if t["assessment"] == "UNKNOWN")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Controls × scopes", len(tiles))
    c2.metric("FAIL", n_fail)
    c3.metric("UNKNOWN", n_unknown)
    c4.metric("Open exceptions", data.open_exceptions(rows))

    # Group tiles by control_id, render a row of scope chips per control.
    by_control: dict[str, list[dict]] = {}
    for t in tiles:
        by_control.setdefault(t["control_id"], []).append(t)

    for control_id, group in by_control.items():
        st.markdown(f"**{control_id}**")
        cols = st.columns(min(len(group), 4))
        for i, t in enumerate(group):
            color = _COLOR.get(t["assessment"], "#57606a")
            label = _LABEL.get(t["assessment"], t["assessment"])
            badge = " ⚠️ changed" if t["transitioned"] else ""
            stale = " · stale" if t["stale"] else ""
            with cols[i % len(cols)]:
                st.markdown(
                    f"<div style='border-left:5px solid {color};padding:6px 10px;"
                    f"margin-bottom:6px;background:#f6f8fa'>"
                    f"<span style='color:{color};font-weight:600'>{label}</span>{badge}<br>"
                    f"<small>{t['project']}/{t['region']} · {_age_str(t['age_seconds'])}{stale}</small>"
                    f"</div>",
                    unsafe_allow_html=True,
                )
