# Container-ready for GCP — runs everywhere in GCP, never localhost.
#   * Collectors  → Cloud Run JOB     (CMD overridden to `python -m aegis.run`)
#   * Event trigger → Cloud Run SERVICE (CMD `python -m aegis.trigger`; listens on $PORT)
#   * Dashboard   → Cloud Run SERVICE (listens on $PORT; install [dashboard] extra)
# Same image can also run on a Compute Engine VM behind IAP if a persistent host
# is preferred. No SA key baked in — auth via the attached service account.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY pyproject.toml ./
COPY src/ ./src/
# Install the [dashboard] extra too (Streamlit) so the same image can run the
# read-only auditor dashboard service; the collector job / trigger service ignore it.
RUN pip install --upgrade pip && pip install ".[dashboard]"

# Cloud Run sets $PORT for services; default to a one-shot run for jobs.
CMD ["python", "-c", "import aegis; print(f'aegis {aegis.__version__} container ready')"]
