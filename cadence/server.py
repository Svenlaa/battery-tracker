"""Local HTTP server for the Cadence web dashboard."""

from __future__ import annotations

import csv
import io
import json
import logging
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import __version__
from .collector import BatteryCollector
from .static_export import RANGES, build_dashboard_payload
from .storage import BatteryStore

log = logging.getLogger("cadence.server")

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml; charset=utf-8"),
    "/favicon.ico": ("favicon.svg", "image/svg+xml; charset=utf-8"),
}

EXPORT_CSV_FIELDS = [
    "ts",
    "status",
    "capacity",
    "energy_wh",
    "energy_full_wh",
    "power_w",
    "voltage_v",
    "ac_online",
    "charger_label",
    "charger_max_w",
    "charge_mode",
    "cycle_count",
    "sleep_before_s",
    "source",
]


class CadenceServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        store: BatteryStore,
        collector: BatteryCollector,
    ) -> None:
        super().__init__(server_address, CadenceRequestHandler)
        self.store = store
        self.collector = collector


class CadenceRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: CadenceServer

    def log_message(self, format: str, *args: Any) -> None:
        log.debug("%s - %s", self.address_string(), format % args)

    def _send_bytes(
        self,
        data: bytes,
        content_type: str,
        status: int = HTTPStatus.OK,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _send_json(self, obj: Any, status: int = HTTPStatus.OK) -> None:
        raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        self._send_bytes(raw, "application/json; charset=utf-8", status=status)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path in STATIC_FILES:
            fname, ctype = STATIC_FILES[path]
            fpath = WEB_DIR / fname
            if not fpath.is_file():
                self._send_json({"error": "Asset not found"}, status=HTTPStatus.NOT_FOUND)
                return
            self._send_bytes(fpath.read_bytes(), ctype)
            return

        if path == "/api/health":
            self._send_json({"ok": True, "version": __version__, "ts": int(time.time())})
            return

        if path == "/api/dashboard":
            range_key = qs.get("range", ["7d"])[0]
            payload = build_dashboard_payload(
                self.server.store,
                range_key,
                current_snapshot=self.server.collector.get_latest_snapshot(),
                upower_info=self.server.collector.get_upower_info(),
                sync_ai=True,
            )
            self._send_json(payload)
            return

        if path == "/api/export":
            fmt = qs.get("format", ["csv"])[0].lower()
            raw_range = qs.get("range", ["all"])[0].lower()
            range_key = raw_range if raw_range in RANGES else "7d"
            if fmt == "json":
                payload = build_dashboard_payload(
                    self.server.store,
                    range_key,
                    current_snapshot=self.server.collector.get_latest_snapshot(),
                    upower_info=self.server.collector.get_upower_info(),
                )
                self._send_bytes(
                    json.dumps(payload, indent=2).encode("utf-8"),
                    "application/json; charset=utf-8",
                    extra_headers={"Content-Disposition": f'attachment; filename="cadence-{range_key}.json"'},
                )
                return

            span = RANGES[range_key]
            since_ts = int(time.time()) - span if span is not None else None
            samples = self.server.store.get_samples(since_ts=since_ts)

            buf = io.StringIO()
            writer = csv.DictWriter(buf, fieldnames=EXPORT_CSV_FIELDS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(samples)
            self._send_bytes(
                buf.getvalue().encode("utf-8"),
                "text/csv; charset=utf-8",
                extra_headers={"Content-Disposition": f'attachment; filename="cadence-{range_key}.csv"'},
            )
            return

        self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)


def run_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    interval_s: float = 15.0,
    auto_import_upower: bool = True,
    db_path: Path | str | None = None,
) -> None:
    store = BatteryStore(db_path=db_path)
    collector = BatteryCollector(
        store=store,
        interval_s=interval_s,
        auto_import_upower=auto_import_upower,
    )
    collector.start()
    httpd = CadenceServer((host, port), store=store, collector=collector)
    log.info("Cadence listening on http://%s:%d", host, port)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        collector.stop()
