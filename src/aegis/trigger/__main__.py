"""Cloud Run **service** entrypoint for the event trigger (`python -m aegis.trigger`).

A minimal stdlib HTTP server (no web-framework dep) that receives Pub/Sub push
deliveries from the CAI feed subscription and hands each to `handle`. Always ACKs
(200) so a transient error doesn't cause redelivery storms; poison messages are
routed to the dead-letter topic by the subscription. Listens on $PORT (Cloud Run).
"""

from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from aegis.trigger import DEFAULT_DEBOUNCE_SECONDS, handle


def _settings() -> tuple[str, str, str, int]:
    project = os.environ.get("AEGIS_PROJECT", "")
    region = os.environ.get("AEGIS_REGION", "")
    job = os.environ.get("AEGIS_COLLECTOR_JOB", "aegis-collector")
    debounce = int(os.environ.get("AEGIS_TRIGGER_DEBOUNCE_SECONDS", str(DEFAULT_DEBOUNCE_SECONDS)))
    return project, region, job, debounce


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802 — http.server API
        length = int(self.headers.get("Content-Length", 0) or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            envelope = json.loads(raw or b"{}")
        except Exception:  # noqa: BLE001 — bad body → ignore, still ACK
            envelope = {}
        project, region, job, debounce = _settings()
        try:
            result = handle(envelope, project=project, region=region, job=job,
                            debounce_seconds=debounce)
        except Exception as exc:  # noqa: BLE001 — never NACK on our own bug (avoid redelivery)
            result = {"status": "error", "detail": str(exc)[:200]}
        print(f"[aegis-trigger] {json.dumps(result, sort_keys=True)}")
        self._respond(result)

    def do_GET(self) -> None:  # noqa: N802 — Cloud Run health probe
        self._respond({"status": "ok"})

    def _respond(self, payload: dict) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(200)  # ALWAYS ack
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args) -> None:  # silence default access logging
        pass


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    print(f"[aegis-trigger] listening on :{port}")
    ThreadingHTTPServer(("", port), _Handler).serve_forever()


if __name__ == "__main__":
    main()
