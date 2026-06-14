#!/usr/bin/env python3
"""PostToolUse guard (PRD §10): after edits under src/**, run the pure-verdict +
re-performance suite and a lightweight secret scan, feeding any failure back to
the model. The tool already ran, so this is advisory (exit 2 → stderr to Claude).
"""

import json
import re
import subprocess
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
# Inline secret patterns (no external dep required). Real CI also runs gitleaks.
SECRET_TOKENS = re.compile(
    r'("private_key"\s*:\s*"-----BEGIN|AIza[0-9A-Za-z_\-]{20,}|'
    r'-----BEGIN (RSA |EC )?PRIVATE KEY-----|"type"\s*:\s*"service_account")'
)


def edited_path(data: dict) -> str:
    ti = data.get("tool_input", {}) or {}
    return ti.get("file_path", "") or ""


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except Exception:
        sys.exit(0)

    path = edited_path(data)
    if not path:
        sys.exit(0)

    msgs = []

    # 1) Secret scan on the edited file's content.
    try:
        text = Path(path).read_text(errors="ignore")
        if SECRET_TOKENS.search(text):
            msgs.append(f"possible secret detected in {path} — do not commit (PRD §9)")
    except Exception:
        pass

    # 2) Run the deterministic verdict suite when src/** changed.
    rel = path.replace(str(PROJECT) + "/", "")
    if rel.startswith("src/") or rel.startswith("tests/"):
        py = PROJECT / ".venv" / "bin" / "python"
        runner = [str(py)] if py.exists() else [sys.executable]
        res = subprocess.run(
            runner + ["-m", "pytest", "tests/verdict", "-q"],
            cwd=PROJECT, capture_output=True, text=True
        )
        if res.returncode != 0:
            msgs.append("verdict suite FAILED:\n" + (res.stdout or "") + (res.stderr or ""))

    if msgs:
        print("[aegis post-tool-use]\n" + "\n".join(msgs), file=sys.stderr)
        sys.exit(2)
    sys.exit(0)


if __name__ == "__main__":
    main()
