#!/usr/bin/env python3
"""Stop / SubagentStop gate (PRD §10): a task is only 'done' if the deterministic
verdict suite passes. Mirrors the CI backstop locally. Exit 2 → keep working.
"""

import subprocess
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]


def main() -> None:
    py = PROJECT / ".venv" / "bin" / "python"
    runner = [str(py)] if py.exists() else [sys.executable]
    res = subprocess.run(
        runner + ["-m", "pytest", "tests/verdict", "-q"],
        cwd=PROJECT, capture_output=True, text=True
    )
    if res.returncode != 0:
        print(
            "[aegis stop] verdict suite is RED — not done until it passes:\n"
            + (res.stdout or "") + (res.stderr or ""),
            file=sys.stderr,
        )
        sys.exit(2)
    sys.exit(0)


if __name__ == "__main__":
    main()
