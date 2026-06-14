"""Event-trigger tests: parse → scope → debounce → run (fakes; no GCP, no network)."""

import base64
import json
from datetime import datetime, timedelta, timezone

from aegis.trigger import (
    handle,
    parse_pubsub_push,
    scope_from_asset,
    should_trigger,
    trigger_run,
)

NOW = datetime(2026, 6, 13, 12, 0, 0, tzinfo=timezone.utc)
BUCKET = "storage.googleapis.com/Bucket"
SINK = "logging.googleapis.com/LogSink"


def _push(asset_type: str, name: str, deleted: bool = False) -> dict:
    """A Pub/Sub push envelope wrapping a CAI feed notification."""
    notif = {"asset": {"name": name, "assetType": asset_type}, "deleted": deleted}
    data = base64.b64encode(json.dumps(notif).encode()).decode()
    return {"message": {"data": data}, "subscription": "projects/p/subscriptions/s"}


class _Exec:
    def __init__(self, *, create_time, completion_time=None):
        self.create_time = create_time
        self.completion_time = completion_time


class _FakeExecClient:
    def __init__(self, executions, raise_=False):
        self._executions = executions
        self._raise = raise_

    def list_executions(self, request):
        if self._raise:
            raise RuntimeError("permission denied")
        return list(self._executions)


class _FakeJobsClient:
    def __init__(self):
        self.calls = []

    def run_job(self, request):
        self.calls.append(request)
        return {"name": request["name"]}


# --- parse + scope -----------------------------------------------------------


def test_parse_wrapped_asset():
    asset = parse_pubsub_push(_push(BUCKET, "//storage.googleapis.com/buckets/x"))
    assert asset["assetType"] == BUCKET
    assert asset["name"] == "//storage.googleapis.com/buckets/x"


def test_parse_malformed_envelope_returns_none():
    assert parse_pubsub_push({}) is None
    assert parse_pubsub_push({"message": {"data": "not-base64!!"}}) is None


def test_scope_from_enrolled_asset():
    assert scope_from_asset({"assetType": BUCKET, "name": "n"}) == {
        "asset_type": BUCKET, "asset_name": "n"
    }


def test_scope_from_unenrolled_asset_is_none():
    assert scope_from_asset({"assetType": "iam.googleapis.com/ServiceAccount", "name": "n"}) is None


# --- debounce decision -------------------------------------------------------


def test_should_trigger_when_no_recent_executions():
    old = _Exec(create_time=NOW - timedelta(hours=1), completion_time=NOW - timedelta(minutes=50))
    assert should_trigger([old], debounce_seconds=120, now=NOW) is True


def test_should_not_trigger_when_execution_running():
    running = _Exec(create_time=NOW - timedelta(hours=1), completion_time=None)
    assert should_trigger([running], debounce_seconds=120, now=NOW) is False


def test_should_not_trigger_within_debounce_window():
    recent = _Exec(create_time=NOW - timedelta(seconds=30), completion_time=NOW - timedelta(seconds=5))
    assert should_trigger([recent], debounce_seconds=120, now=NOW) is False


# --- trigger_run shape -------------------------------------------------------


def test_trigger_run_injects_scope_env_overrides():
    jobs = _FakeJobsClient()
    trigger_run(jobs, "p", "europe-west1", "aegis-collector",
                {"asset_type": BUCKET, "asset_name": "//b/x"})
    assert len(jobs.calls) == 1
    req = jobs.calls[0]
    assert req["name"] == "projects/p/locations/europe-west1/jobs/aegis-collector"
    env = {e["name"]: e["value"] for e in req["overrides"]["container_overrides"][0]["env"]}
    assert env == {"AEGIS_SCOPE_ASSET_TYPE": BUCKET, "AEGIS_SCOPE_ASSET_NAME": "//b/x"}


# --- handle (end-to-end with fakes) ------------------------------------------


def _handle(envelope, execs, raise_=False, jobs=None):
    return handle(
        envelope, project="p", region="europe-west1", job="aegis-collector",
        debounce_seconds=120, jobs_client=jobs or _FakeJobsClient(),
        executions_client=_FakeExecClient(execs, raise_=raise_), now=NOW,
    )


def test_handle_triggers_on_drift_when_idle():
    jobs = _FakeJobsClient()
    res = handle(
        _push(SINK, "//logging.../sinks/aegis-org-sink"),
        project="p", region="europe-west1", job="aegis-collector",
        debounce_seconds=120, jobs_client=jobs,
        executions_client=_FakeExecClient([]), now=NOW,
    )
    assert res["status"] == "triggered"
    assert res["scope"]["asset_type"] == SINK
    assert len(jobs.calls) == 1


def test_handle_debounces_when_run_in_flight():
    jobs = _FakeJobsClient()
    running = _Exec(create_time=NOW - timedelta(minutes=2), completion_time=None)
    res = handle(
        _push(BUCKET, "//b/x"), project="p", region="europe-west1", job="aegis-collector",
        debounce_seconds=120, jobs_client=jobs,
        executions_client=_FakeExecClient([running]), now=NOW,
    )
    assert res["status"] == "debounced"
    assert jobs.calls == []  # NOT run-per-event


def test_handle_ignores_unenrolled_asset():
    res = _handle(_push("iam.googleapis.com/ServiceAccount", "//sa/x"), [])
    assert res["status"] == "ignored"


def test_handle_triggers_when_execution_history_unreadable():
    # Conservative: can't read history → allow the (idempotent) run, don't miss drift.
    jobs = _FakeJobsClient()
    res = handle(
        _push(BUCKET, "//b/x"), project="p", region="europe-west1", job="aegis-collector",
        debounce_seconds=120, jobs_client=jobs,
        executions_client=_FakeExecClient([], raise_=True), now=NOW,
    )
    assert res["status"] == "triggered"
    assert len(jobs.calls) == 1
