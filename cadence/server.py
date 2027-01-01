"""Local HTTP + Server-Sent Events server for the Cadence web dashboard."""

from __future__ import annotations

import csv
import io
import json
import logging
import queue
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import __version__
from .ai_usage import compute_ai_usage_analytics
from .analytics import compute_analytics
from .collector import BatteryCollector
from .storage import BatteryStore
from .system_analytics import compute_system_analytics
from .upower_import import import_upower_history
from .wellbeing import compute_wellbeing_analytics

log = logging.getLogger("cadence.server")

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

RANGE_SECONDS = {
    "6h": 6 * 3600,
    "24h": 24 * 3600,
    "7d": 7 * 86400,
    "30d": 30 * 86400,
    "all": None,
}

STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml; charset=utf-8"),
    "/favicon.ico": ("favicon.svg", "image/svg+xml; charset=utf-8"),
}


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

    def _resolve_since(self, range_param: str) -> tuple[str, int | None]:
        key = range_param.lower() if range_param.lower() in RANGE_SECONDS else "7d"
        span = RANGE_SECONDS[key]
        since_ts = int(time.time()) - span if span is not None else None
        return key, since_ts

    def do_HEAD(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path in STATIC_FILES:
            fname, ctype = STATIC_FILES[parsed.path]
            fpath = WEB_DIR / fname
            if fpath.is_file():
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(fpath.stat().st_size))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                return
        elif parsed.path == "/api/health":
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            return
        self.send_response(HTTPStatus.NOT_FOUND)
        self.end_headers()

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

        if path == "/api/live":
            snap = self.server.collector.get_latest_snapshot()
            self._send_json(
                {
                    "ok": True,
                    "current": snap,
                    "upower": self.server.collector.get_upower_info(),
                }
            )
            return

        if path == "/api/dashboard":
            range_key, since_ts = self._resolve_since(qs.get("range", ["7d"])[0])
            samples = self.server.store.get_samples(since_ts=since_ts)
            sys_samples = self.server.store.get_system_samples(since_ts=since_ts)
            snap = self.server.collector.get_latest_snapshot()
            upower_info = self.server.collector.get_upower_info()
            hw_info = self.server.collector.get_hardware_info()
            cur_sys = self.server.collector.get_latest_system_snapshot()
            payload = compute_analytics(
                samples=samples,
                current_snapshot=snap,
                upower_info=upower_info,
            )
            payload["system"] = compute_system_analytics(
                system_samples=sys_samples,
                current_system=cur_sys,
                hardware=hw_info,
                events=self.server.store.get_system_events(limit=40),
                battery_samples=samples,
            )
            payload["wellbeing"] = compute_wellbeing_analytics(since_ts=since_ts)
            payload["ai_usage"] = compute_ai_usage_analytics(self.server.store, since_ts=since_ts, sync=True)
            payload["range"] = range_key
            payload["stats"] = self.server.store.get_stats()
            payload["version"] = __version__
            self._send_json(payload)
            return

        if path == "/api/export":
            fmt = qs.get("format", ["csv"])[0].lower()
            range_key, since_ts = self._resolve_since(qs.get("range", ["all"])[0])
            samples = self.server.store.get_samples(since_ts=since_ts)
            if fmt == "json":
                snap = self.server.collector.get_latest_snapshot()
                payload = compute_analytics(samples=samples, current_snapshot=snap)
                raw = json.dumps(payload, indent=2).encode("utf-8")
                self._send_bytes(
                    raw,
                    "application/json; charset=utf-8",
                    extra_headers={
                        "Content-Disposition": f'attachment; filename="cadence-{range_key}.json"'
                    },
                )
                return

            buf = io.StringIO()
            fieldnames = [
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
            writer = csv.DictWriter(buf, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(samples)
            self._send_bytes(
                buf.getvalue().encode("utf-8"),
                "text/csv; charset=utf-8",
                extra_headers={
                    "Content-Disposition": f'attachment; filename="cadence-{range_key}.csv"'
                },
            )
            return

        if path == "/api/stream":
            self._handle_sse()
            return

        self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/import-upower":
            result = import_upower_history(self.server.store)
            self._send_json(result)
            return

        if parsed.path == "/api/sample-now":
            sample = self.server.collector.sample_once()
            self._send_json({"ok": sample is not None, "sample": sample})
            return

        self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

    def _handle_sse(self) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        q = self.server.collector.subscribe()
        try:
            # Immediately push latest snapshot on connect
            latest = self.server.collector.get_latest_snapshot()
            if latest:
                msg = f"event: sample\ndata: {json.dumps({'type': 'sample', 'sample': latest})}\n\n"
                self.wfile.write(msg.encode("utf-8"))
                self.wfile.flush()

            while True:
                try:
                    event = q.get(timeout=20.0)
                    msg = f"event: sample\ndata: {json.dumps(event)}\n\n"
                    self.wfile.write(msg.encode("utf-8"))
                    self.wfile.flush()
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.server.collector.unsubscribe(q)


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
