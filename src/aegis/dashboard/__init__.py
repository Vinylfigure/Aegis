"""Read-only Streamlit auditor dashboard (PRD §8) — the product surface.

STRICTLY READ-ONLY toward GCP. BigQuery is a NAVIGATION index only — a verdict is
NEVER served from it. On the auditor-sampling view the dashboard pulls the actual
WORM object from GCS and RE-VERIFIES its SHA-256 (the same `schema.record_hash`
used at write time) before displaying anything. UNKNOWN renders as amber
loss-of-visibility, never silent PASS. Credentials are ADC from the attached Cloud
Run service account — no keys. Zero LLM.

`data.py` holds the data-access + pure shaping layer and imports WITHOUT Streamlit
(so it is unit-testable); the view modules add the `st.*` presentation.
"""
