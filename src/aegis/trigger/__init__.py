"""Event-driven collection trigger (PRD §2 — react to drift, not just the hourly floor).

A Cloud Run **service** subscribed (Pub/Sub push) to the Cloud Asset Inventory feed.
On a compliance-relevant config/IAM change it kicks a SCOPED collection run of the
`aegis-collector` Cloud Run **job** (env-override the changed asset) — so evidence
refreshes within seconds, while the hourly scheduled sweep stays the completeness floor.

Scale safety (20X): this does NOT run-per-event. It DEBOUNCES — if a run is already
executing or one started within the debounce window, it ack-and-skips (a change storm
collapses to a bounded run rate). The pure parts (parse / scope / debounce decision)
are unit-tested; GCP clients are built lazily so the module imports without the SDKs.
"""

from __future__ import annotations

import base64
import json
from datetime import datetime, timezone

from aegis.discovery import C1_ASSET_TYPES

# The asset types our collectors produce evidence for. A change to anything else
# (e.g. an IAM service account) is ignored — no point re-collecting for it.
ENROLLED_ASSET_TYPES = set(C1_ASSET_TYPES)

DEFAULT_DEBOUNCE_SECONDS = 120


# --- pure: parse + scope -----------------------------------------------------


def parse_pubsub_push(envelope: dict) -> dict | None:
    """Extract the changed ASSET dict from a Pub/Sub push envelope, or None.

    Push envelope: ``{"message": {"data": base64(json)}, "subscription": ...}``.
    The decoded data is a Cloud Asset Inventory feed notification — a TemporalAsset
    carrying ``asset`` (with ``name`` + ``assetType``). Tolerant of both the wrapped
    (``{"asset": {...}}``) and bare forms; returns None on anything malformed.
    """
    if not isinstance(envelope, dict):
        return None
    msg = envelope.get("message")
    if not isinstance(msg, dict) or not msg.get("data"):
        return None
    try:
        payload = json.loads(base64.b64decode(msg["data"]))
    except Exception:  # noqa: BLE001 — malformed message → ignore (DLQ handles poison)
        return None
    if not isinstance(payload, dict):
        return None
    asset = payload.get("asset")
    if isinstance(asset, dict):
        out = dict(asset)
        out.setdefault("deleted", payload.get("deleted", False))
        return out
    if "assetType" in payload or "asset_type" in payload:
        return payload
    return None


def scope_from_asset(asset: dict) -> dict | None:
    """Map a changed asset to a collection scope, or None if not enrolled."""
    if not isinstance(asset, dict):
        return None
    asset_type = asset.get("assetType") or asset.get("asset_type")
    if asset_type not in ENROLLED_ASSET_TYPES:
        return None
    return {"asset_type": asset_type, "asset_name": asset.get("name", "")}


# --- pure: debounce decision -------------------------------------------------


def _execution_running(ex) -> bool:
    """An execution with no completion_time is still running."""
    return not getattr(ex, "completion_time", None)


def should_trigger(executions, *, debounce_seconds: int, now: datetime) -> bool:
    """Decide whether to start a new run given recent executions (PURE).

    Skip (coalesce) if any execution is still RUNNING, or any started within the
    debounce window — the in-flight/recent run already covers this drift. This is
    what makes event-driven collection safe at 20X (a burst → at most ~1 run/window).
    """
    for ex in executions:
        if _execution_running(ex):
            return False
        created = getattr(ex, "create_time", None)
        if created is not None and (now - created).total_seconds() < debounce_seconds:
            return False
    return True


# --- impure (lazy GCP): list executions + run the job ------------------------


def make_clients():
    """Build the run_v2 (Executions, Jobs) clients (lazy import; auth via SA)."""
    from google.cloud import run_v2

    return run_v2.JobsClient(), run_v2.ExecutionsClient()


def list_recent_executions(executions_client, project: str, region: str, job: str) -> list:
    """Recent executions of the collector job; [] if history can't be read.

    A read failure is conservatively treated as "no recent run" (allow the trigger):
    a possibly-redundant idempotent run beats a missed drift event.
    """
    parent = f"projects/{project}/locations/{region}/jobs/{job}"
    try:
        return list(executions_client.list_executions(request={"parent": parent}))
    except Exception:  # noqa: BLE001 — can't read history → allow (idempotent run)
        return []


def trigger_run(jobs_client, project: str, region: str, job: str, scope: dict):
    """Run the collector job with the changed asset injected as env overrides."""
    request = {
        "name": f"projects/{project}/locations/{region}/jobs/{job}",
        "overrides": {
            "container_overrides": [
                {
                    "env": [
                        {"name": "AEGIS_SCOPE_ASSET_TYPE", "value": scope.get("asset_type", "")},
                        {"name": "AEGIS_SCOPE_ASSET_NAME", "value": scope.get("asset_name", "")},
                    ]
                }
            ]
        },
    }
    return jobs_client.run_job(request=request)


# --- orchestration -----------------------------------------------------------


def handle(
    envelope: dict,
    *,
    project: str,
    region: str,
    job: str,
    debounce_seconds: int = DEFAULT_DEBOUNCE_SECONDS,
    jobs_client=None,
    executions_client=None,
    now: datetime | None = None,
) -> dict:
    """Process one push delivery → ignore / debounce / trigger. Never raises.

    Returns a status dict; the HTTP layer always ACKs (200) so a transient issue
    doesn't trigger Pub/Sub redelivery storms (poison messages go to the DLQ).
    """
    asset = parse_pubsub_push(envelope)
    if asset is None:
        return {"status": "ignored", "reason": "no asset in message"}
    scope = scope_from_asset(asset)
    if scope is None:
        return {"status": "ignored", "reason": f"asset type not enrolled: "
                f"{asset.get('assetType') or asset.get('asset_type')}"}

    now = now or datetime.now(timezone.utc)
    if jobs_client is None or executions_client is None:
        j, e = make_clients()
        jobs_client = jobs_client or j
        executions_client = executions_client or e

    executions = list_recent_executions(executions_client, project, region, job)
    if not should_trigger(executions, debounce_seconds=debounce_seconds, now=now):
        return {"status": "debounced", "scope": scope}

    trigger_run(jobs_client, project, region, job, scope)
    return {"status": "triggered", "scope": scope}
