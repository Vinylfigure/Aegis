"""Alerting — Google Chat on transitions, not steady-state (PRD §8, §15).

The dashboard is the source of truth for current health. Google Chat carries
only a per-run digest + immediate high-severity TRANSITIONS (new/changed FAIL,
UNKNOWN/loss-of-visibility, incomplete run, integrity-chain break), threaded per
run, severity-routed, deep-linked to the dashboard. Alert on transitions, not
levels, to avoid fatigue. Fan-out via Pub/Sub topic `aegis-runs`.

STUB: signatures only. Implemented later.
"""

from __future__ import annotations


def alert_transition(run_id: str, severity: str, message: str, deep_link: str) -> None:
    raise NotImplementedError("Google Chat transition alert via Pub/Sub — implemented later")
