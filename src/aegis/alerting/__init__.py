"""Alerting — Google Chat on transitions, not steady-state (PRD §8, §15).

The dashboard is the source of truth for current health. Google Chat carries
only a per-run digest + immediate TRANSITIONS into an alerting state (new/changed
FAIL, UNKNOWN/loss-of-visibility, or a backup-eligible resource that became an
unenrolled FINDING), threaded per run, severity-routed. Alert on transitions, not
levels, to avoid fatigue. Fan-out via Pub/Sub topic `aegis-runs`.

`compute_transitions` and the card/link builders are the PURE testable core. The
publish/POST side imports its GCP / urllib clients LAZILY so this module imports
without the google-cloud SDKs (the publisher is mocked or injected in tests).
"""

from __future__ import annotations

import json
from urllib.parse import quote

# Assessments that warrant an alert when newly reached. FINDING (a backup-eligible
# resource left unenrolled) is alert-worthy too — it's how a new/unprotected resource
# surfaces — so it rides the same transition path, at a lower severity than FAIL/UNKNOWN.
_HIGH = {"FAIL", "UNKNOWN"}
_ALERTING = _HIGH | {"FINDING"}

_SEVERITY_ICON = {"high": "🔴", "medium": "🟠", "low": "⚪"}


def _severity(to: str) -> str:
    """FAIL/UNKNOWN are high-severity; FINDING (unenrolled) is medium."""
    if to in _HIGH:
        return "high"
    if to == "FINDING":
        return "medium"
    return "low"


def compute_transitions(prev: dict[str, str], curr: dict[str, str]) -> list[dict]:
    """Return only NEW or CHANGED alerting transitions (pure; PRD §8).

    Alert on transitions, not levels:
      - a key whose value CHANGED and is now FAIL/UNKNOWN/FINDING → alert
      - a NEW key (absent in `prev`) that is FAIL/UNKNOWN/FINDING → alert
    Ignore steady-state (unchanged value, incl. steady FAIL/UNKNOWN/FINDING),
    PASS→PASS, and any transition INTO a non-alerting state (e.g. FAIL→PASS
    recovery, new PASS). Each transition is {key, from, to, severity}, sorted by key.
    """
    transitions: list[dict] = []
    for key in sorted(curr):
        to = curr[key]
        frm = prev.get(key)
        if to == frm:
            continue  # steady-state, no transition
        if to not in _ALERTING:
            continue  # recovery / new PASS — not alert-worthy
        transitions.append(
            {
                "key": key,
                "from": frm if frm is not None else "ABSENT",
                "to": to,
                "severity": _severity(to),
            }
        )
    return transitions


# --- deep links (pure) -------------------------------------------------------


def logs_explorer_url(project: str, resource_id: str) -> str:
    """Logs Explorer pre-filtered to admin-activity entries touching this resource.

    The auditor clicks through to see WHO changed it and WHEN. `resource_id` may be a
    bucket URI (`gs://…`) — strip the scheme so the substring match hits the audit log's
    `resourceName`.
    """
    needle = resource_id.replace("gs://", "")
    query = (
        f'logName="projects/{project}/logs/cloudaudit.googleapis.com%2Factivity" '
        f'AND protoPayload.resourceName:"{needle}"'
    )
    # safe="" so the filter's path slashes are encoded — unencoded slashes inside the
    # ;query= matrix segment make the console SPA router 404 ("URL not found").
    return f"https://console.cloud.google.com/logs/query;query={quote(query, safe='')}?project={project}"


def bq_evidence_url(project: str, dataset: str, control_id: str, resource_id: str) -> str:
    """BigQuery console link pre-filled with the evidence history for this control+resource."""
    sql = (
        "SELECT run_id, assessment, resource_type, collected_at "
        f"FROM `{project}.{dataset}.evidence` "
        f"WHERE control_id='{control_id}' AND resource_id='{resource_id}' "
        "ORDER BY run_id DESC LIMIT 20"
    )
    return f"https://console.cloud.google.com/bigquery?project={project}&sql={quote(sql, safe='')}"


# --- Google Chat cardsV2 (pure) ---------------------------------------------


def _row(label: str, text: str) -> dict:
    return {"decoratedText": {"topLabel": label, "text": text, "wrapText": True}}


def build_chat_card(
    run_id: str,
    transitions: list[dict],
    records: dict[str, dict] | None,
    actors: dict[str, dict] | None,
    ctx: dict | None,
) -> dict:
    """Build the Google Chat cardsV2 message body (pure — no I/O).

    `records[key]` carries the per-transition context: control_id, project, region,
    resource_type, resource_id, reason, collected_at. `actors[key]` (optional) carries
    the best-effort change actor: principalEmail, methodName, timestamp. `ctx` carries
    {project, dataset} for the evidence link. Renders one section per transition with a
    Logs Explorer + BigQuery button. Threaded by run_id.
    """
    records = records or {}
    actors = actors or {}
    ctx = ctx or {}
    dataset = ctx.get("dataset", "aegis_evidence")
    n = len(transitions)
    sections = []
    for t in transitions:
        key = t["key"]
        rec = records.get(key, {})
        control = rec.get("control_id", key.split("|", 1)[0])
        rid = rec.get("resource_id", key)
        project = rec.get("project", ctx.get("project", ""))
        region = rec.get("region", "")
        icon = _SEVERITY_ICON.get(t["severity"], "•")
        widgets = [
            _row("Verdict", f"{t['from']} → {t['to']}"),
            _row("Resource", f"{rid} ({project}/{region})" if region else f"{rid} ({project})"),
        ]
        if rec.get("reason"):
            widgets.append(_row("Reason", rec["reason"]))
        actor = actors.get(key) or {}
        if actor.get("principalEmail"):
            widgets.append(_row("Who", actor["principalEmail"]))
            when = " · ".join(x for x in (actor.get("timestamp"), actor.get("methodName")) if x)
            if when:
                widgets.append(_row("When", when))
        if rec.get("collected_at"):
            widgets.append(_row("Detected", rec["collected_at"]))
        if project:
            widgets.append(
                {
                    "buttonList": {
                        "buttons": [
                            {
                                "text": "Logs Explorer",
                                "onClick": {"openLink": {"url": logs_explorer_url(project, rid)}},
                            },
                            {
                                "text": "BigQuery evidence",
                                "onClick": {
                                    "openLink": {
                                        "url": bq_evidence_url(project, dataset, control, rid)
                                    }
                                },
                            },
                        ]
                    }
                }
            )
        sections.append({"header": f"{icon} {control} — {rid}", "widgets": widgets})

    return {
        "cardsV2": [
            {
                "cardId": f"aegis-{run_id}",
                "card": {
                    "header": {
                        "title": f"🚨 Aegis — {n} transition(s)",
                        "subtitle": f"run {run_id}",
                    },
                    "sections": sections,
                },
            }
        ],
        "thread": {"threadKey": run_id},
    }


def _text_body(run_id: str, transitions: list[dict]) -> dict:
    """Plain-text fallback (no per-transition records available)."""
    lines = [f"*Aegis run {run_id}* — {len(transitions)} transition(s):"]
    for t in transitions:
        lines.append(f"• [{t['severity']}] {t['key']}: {t['from']} → {t['to']}")
    return {"text": "\n".join(lines), "thread": {"threadKey": run_id}}


def alert_transitions(
    topic: str,
    run_id: str,
    transitions: list[dict],
    chat_webhook: str | None = None,
    *,
    publisher=None,
    records: dict[str, dict] | None = None,
    actors: dict[str, dict] | None = None,
    ctx: dict | None = None,
) -> None:
    """Publish a per-run digest + transitions to Pub/Sub; optionally POST to Chat.

    No-op when there are no transitions (alert on transitions, not levels). When
    `records`/`ctx` are supplied the Chat message is a rich cardsV2 (control, resource,
    who/when, reason, deep links); otherwise it falls back to the plain-text digest.
    `publisher` lets tests inject a fake Pub/Sub publisher. GCP / urllib imports are lazy.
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

        if records is not None or ctx is not None:
            body_dict = build_chat_card(run_id, transitions, records, actors, ctx)
        else:
            body_dict = _text_body(run_id, transitions)
        body = json.dumps(body_dict)
        req = urllib.request.Request(
            chat_webhook,
            data=body.encode("utf-8"),
            headers={"Content-Type": "application/json; charset=UTF-8"},
            method="POST",
        )
        urllib.request.urlopen(req)  # noqa: S310 — fixed Chat webhook URL
