"""Alerting — Google Chat on transitions, not steady-state (PRD §8, §15).

The dashboard is the source of truth for current health. Google Chat carries
only a per-run digest + immediate high-severity TRANSITIONS (new/changed FAIL,
UNKNOWN/loss-of-visibility, incomplete run, integrity-chain break), threaded per
run, severity-routed, deep-linked to the dashboard. Alert on transitions, not
levels, to avoid fatigue. Fan-out via Pub/Sub topic `aegis-runs`.

`compute_transitions` is the PURE testable core. The publish/POST side imports
its GCP / urllib clients LAZILY so this module imports without the google-cloud
SDKs (the publisher is mocked or injected in tests).
"""

from __future__ import annotations

import json

# Assessments that warrant a high-severity alert when newly reached.
_ALERTING = {"FAIL", "UNKNOWN"}


def _severity(to: str) -> str:
    """UNKNOWN (loss of visibility) and FAIL are both high-severity transitions."""
    return "high" if to in _ALERTING else "low"


def compute_transitions(prev: dict[str, str], curr: dict[str, str]) -> list[dict]:
    """Return only NEW or CHANGED high-severity transitions (pure; PRD §8).

    Alert on transitions, not levels:
      - a key whose value CHANGED and is now FAIL/UNKNOWN → alert
      - a NEW key (absent in `prev`) that is FAIL/UNKNOWN → alert
    Ignore steady-state (unchanged value, incl. steady FAIL/UNKNOWN), PASS→PASS,
    and any transition INTO a non-alerting state (e.g. FAIL→PASS recovery, new
    PASS). Each transition is {key, from, to, severity}, sorted by key.
    """
    transitions: list[dict] = []
    for key in sorted(curr):
        to = curr[key]
        frm = prev.get(key)
        if to == frm:
            continue  # steady-state, no transition
        if to not in _ALERTING:
            continue  # recovery / new PASS — not high-severity
        transitions.append(
            {
                "key": key,
                "from": frm if frm is not None else "ABSENT",
                "to": to,
                "severity": _severity(to),
            }
        )
    return transitions


def alert_transitions(
    topic: str,
    run_id: str,
    transitions: list[dict],
    chat_webhook: str | None = None,
    *,
    publisher=None,
) -> None:
    """Publish a per-run digest + transitions to Pub/Sub; optionally POST to Chat.

    No-op when there are no transitions (alert on transitions, not levels).
    `publisher` lets tests inject a fake Pub/Sub publisher. GCP / urllib imports
    are lazy so this module loads without the SDKs.
    """
    if not transitions:
        return  # nothing changed — stay silent

    digest = {
        "run_id": run_id,
        "transition_count": len(transitions),
        "transitions": transitions,
    }
    payload = json.dumps(digest, sort_keys=True, separators=(",", ":")).encode("utf-8")

    if publisher is None:
        from google.cloud import pubsub_v1  # lazy: not needed for unit tests

        publisher = pubsub_v1.PublisherClient()

    publisher.publish(topic, payload, run_id=run_id)

    if chat_webhook:
        import urllib.request  # lazy

        lines = [f"*Aegis run {run_id}* — {len(transitions)} transition(s):"]
        for t in transitions:
            lines.append(f"• [{t['severity']}] {t['key']}: {t['from']} → {t['to']}")
        body = json.dumps({"text": "\n".join(lines), "thread": {"threadKey": run_id}})
        req = urllib.request.Request(
            chat_webhook,
            data=body.encode("utf-8"),
            headers={"Content-Type": "application/json; charset=UTF-8"},
            method="POST",
        )
        urllib.request.urlopen(req)  # noqa: S310 — fixed Chat webhook URL
