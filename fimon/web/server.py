"""Standard-library HTTP server for the dashboard. Binds to localhost only: the report data
includes iShares holdings, which are for personal, non-commercial use."""
from __future__ import annotations

import json
import mimetypes
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from . import api

STATIC = Path(__file__).resolve().parent / "static"


class Handler(BaseHTTPRequestHandler):
    def __init__(self, *args, reports: Path, db: Path, **kw):
        self.reports, self.db = reports, db
        super().__init__(*args, **kw)

    def log_message(self, fmt, *args):      # keep the terminal quiet
        pass

    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj):
        self._send(code, json.dumps(obj, allow_nan=False).encode(), "application/json")

    def route(self, path: str):
        """(status, payload) for an /api/ path."""
        parts = [unquote(p) for p in path.strip("/").split("/")][1:]
        if parts == ["dates"]:
            return 200, api.dates(self.reports)
        if parts == ["runs"]:
            return 200, api.runs(self.db)
        if parts == ["evals"]:
            return 200, api.evals()
        if len(parts) == 2 and parts[0] in ("day", "brief"):
            try:
                out = api.day(self.reports, parts[1]) if parts[0] == "day" else api.brief(self.reports, parts[1])
            except ValueError as e:
                return 400, {"error": str(e)}
            except FileNotFoundError:
                return 404, {"error": "no reports for that date"}
            return (200, out) if out is not None else (404, {"error": "no brief for that date"})
        return 404, {"error": "unknown endpoint"}

    def do_GET(self):
        path = urlparse(self.path).path
        if path.startswith("/api/"):
            code, payload = self.route(path)
            return self._json(code, payload)
        name = "index.html" if path in ("", "/") else path.lstrip("/")
        f = (STATIC / name).resolve()
        if STATIC not in f.parents or not f.is_file():
            return self._send(404, b"not found", "text/plain")
        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        self._send(200, f.read_bytes(), ctype)


def make_server(reports: Path, db: Path, port: int = 8000, host: str = "127.0.0.1") -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), partial(Handler, reports=reports, db=db))
