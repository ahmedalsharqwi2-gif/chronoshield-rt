"""Localhost-only ingest receiver (TCP, JSON lines) and dashboard HTTP server.

Security: binds 127.0.0.1 only; refuses non-loopback bind addresses; line size
is bounded; per-connection event cap; token optional but checked if set.
"""
import json
import os
import socketserver
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from . import analysis, presentation, replay
from .protocol import MAX_LINE

LOOPBACK = ("127.0.0.1", "localhost", "::1")
MAX_EVENTS_PER_CONN = 1_000_000


def _check_host(host):
    if host not in LOOPBACK:
        raise ValueError("ChronoShield binds to loopback only")


def make_ingest(store, host="127.0.0.1", port=0, token=None):
    _check_host(host)

    class H(socketserver.StreamRequestHandler):
        def handle(self):
            if token:
                first = self.rfile.readline(MAX_LINE + 1)
                if first.strip() != ("AUTH " + token).encode():
                    return
            for _ in range(MAX_EVENTS_PER_CONN):
                raw = self.rfile.readline(MAX_LINE + 1)
                if not raw:
                    return
                if len(raw) > MAX_LINE:
                    store.stats["invalid"] += 1
                    return  # drop connection on oversized line
                store.add_line(raw.strip())

    class S(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    srv = S((host, port), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


DASH_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "dashboard")


def make_dashboard(store, host="127.0.0.1", port=0, mode="live",
                   presentation_mode=False):
    """presentation_mode hides every nanosecond figure in the UI.

    Opt-in only. The analysis, the metrics and the exports are computed the
    same way either way; see chronoshield/presentation.py for why.
    """
    _check_host(host)

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, body, ctype="application/json"):
            b = body.encode() if isinstance(body, str) else body
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            evs = store.events()
            if self.path == "/api/state":
                inc = analysis.detect(evs)
                payload = {
                    "mode": mode, "origin": store.origin or "unknown",
                    "stats": store.stats, "tasks": analysis.task_stats(evs),
                    "ipc": analysis.ipc_stats(evs),
                    "incidents": [i.to_dict() for i in inc],
                    "graph": analysis.DEPENDENCIES,
                    "faults": [e for e in evs if e["kind"] == "fault"],
                    "recent": [e for e in evs if e["kind"] == "job"][-200:],
                    "presentation": False,
                }
                if presentation_mode:
                    payload = presentation.redact_state(payload)
                self._send(json.dumps(payload))
            elif self.path == "/export.json":
                inc = analysis.detect(evs)
                self._send(replay.to_json(evs, inc, analysis.task_stats(evs),
                                          store.origin))
            elif self.path == "/export.csv":
                self._send(replay.events_to_csv(evs), "text/csv")
            elif self.path in ("/", "/index.html"):
                with open(os.path.join(DASH_DIR, "index.html"), "rb") as f:
                    self._send(f.read(), "text/html; charset=utf-8")
            else:
                self.send_response(404)
                self.end_headers()

    srv = HTTPServer((host, port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
