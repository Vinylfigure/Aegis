"""GCP client-path smoke test (PRD §13.8 AI-risk: hallucinated client paths).

Pass 1 caught `google.cloud.logging_v2.ConfigServiceV2Client` (does not exist;
the GAPIC client lives under `logging_v2.services.config_service_v2`) only on the
first LIVE run. This test pins the REAL import path of every GCP client symbol
used in `src/aegis`, so a hallucinated/drifted path fails in CI instead.

The fast determinism suite runs on dev deps only (no GCP SDKs) — there this whole
module is SKIPPED. The dedicated CI job (`pip install .`) installs the runtime
deps and runs this test for real, where a wrong path raises ImportError.
"""

import importlib

import pytest

# (module path, attribute) for every real GCP client symbol imported in src/aegis.
# Keep in lockstep with the lazy imports in collectors / run / discovery / alerting /
# evidence / trigger.
GCP_CLIENT_PATHS = [
    ("google.cloud.asset_v1", "AssetServiceClient"),          # discovery
    ("google.cloud.asset_v1", "ContentType"),                 # discovery (list_assets)
    ("google.cloud.bigquery", "Client"),                      # run / evidence index
    ("google.cloud.storage", "Client"),                       # evidence WORM store
    ("google.cloud.monitoring_v3", "AlertPolicyServiceClient"),  # audit_logging
    ("google.cloud.pubsub_v1", "PublisherClient"),            # alerting fan-out
    ("google.cloud.run_v2", "JobsClient"),                    # trigger: jobs.run
    ("google.cloud.run_v2", "ExecutionsClient"),              # trigger: debounce
    ("google.cloud.logging_v2.services.config_service_v2", "ConfigServiceV2Client"),
    ("google.cloud.logging_v2.services.metrics_service_v2", "MetricsServiceV2Client"),
    ("googleapiclient.discovery", "build"),                   # crm / sqladmin / compute
]

# Skip the whole module when the GCP SDKs aren't installed (dev-deps-only run).
pytest.importorskip(
    "google.cloud.storage", reason="GCP SDKs not installed (dev-deps-only run)"
)


@pytest.mark.parametrize(
    "module_path,attr",
    GCP_CLIENT_PATHS,
    ids=[f"{m}.{a}" for m, a in GCP_CLIENT_PATHS],
)
def test_gcp_client_path_resolves(module_path, attr):
    """The module imports AND exposes the symbol — i.e. the client path is real."""
    module = importlib.import_module(module_path)
    assert hasattr(module, attr), f"{module_path} has no attribute {attr!r} — client path drifted"
