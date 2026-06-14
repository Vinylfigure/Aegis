"""Cloud Run **service** entrypoint for the dashboard (`python -m aegis.dashboard`).

Launches Streamlit on $PORT (Cloud Run sets it; defaults to 8501 locally), bound to
0.0.0.0 and headless. Same `python -m` invocation idiom as the collector job and the
event trigger so the container CMD stays uniform.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def main() -> None:
    from streamlit.web import cli as stcli

    port = os.environ.get("PORT", "8501")
    app = str(Path(__file__).with_name("app.py"))
    sys.argv = [
        "streamlit", "run", app,
        "--server.port", port,
        "--server.address", "0.0.0.0",
        "--server.headless", "true",
        "--browser.gatherUsageStats", "false",
    ]
    sys.exit(stcli.main())


if __name__ == "__main__":
    main()
