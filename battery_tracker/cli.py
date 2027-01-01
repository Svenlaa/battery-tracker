"""CLI entrypoint for Battery Tracker daemon, terminal status, and systemd integration."""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from . import __version__
from .analytics import compute_analytics
from .sensors import get_upower_summary, read_battery_snapshot
from .server import run_server
from .static_export import run_update
from .storage import BatteryStore
from .upower_import import import_upower_history

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WEB_DATA_DIR = PROJECT_ROOT / "web" / "data"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = int(os.environ.get("BATTERY_TRACKER_PORT", "8765"))
VHOST_URL = os.environ.get("BATTERY_TRACKER_URL", "https://battery.test")

ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
  <rect x="3" y="3" width="58" height="58" rx="15" fill="#1e1e2e" stroke="#313244" stroke-width="2.5"/>
  <rect x="12" y="20" width="35" height="24" rx="5.5" fill="none" stroke="#a6e3a1" stroke-width="4"/>
  <rect x="50" y="27" width="4.5" height="10" rx="2.2" fill="#a6e3a1"/>
  <path d="M31.5 23.5 24 33.5h6l-1.5 7L36 30.5h-6z" fill="#89b4fa"/>
</svg>
"""


def _fmt_dur(seconds: float | None) -> str:
    if seconds is None or seconds <= 0:
        return "—"
    mins = int(round(seconds / 60))
    h, m = divmod(mins, 60)
    if h and m:
        return f"{h}h {m}m"
    if h:
        return f"{h}h"
    return f"{m}m"


def _open_url(url: str) -> None:
    # Prefer standalone app window if Chromium/Chrome is installed, fallback to xdg-open
    for browser in ("google-chrome-beta", "google-chrome", "chromium", "chromium-browser"):
        if shutil.which(browser):
            subprocess.Popen(
                [browser, f"--app={url}"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return
    if shutil.which("xdg-open"):
        subprocess.Popen(
            ["xdg-open", url],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    else:
        print(f"Open in browser: {url}")


def cmd_serve(args: argparse.Namespace) -> int:
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    if args.open:
        url = f"http://{args.host}:{args.port}"
        import threading

        def _delayed_open() -> None:
            time.sleep(0.8)
            _open_url(url)

        threading.Thread(target=_delayed_open, daemon=True).start()

    run_server(
        host=args.host,
        port=args.port,
        interval_s=args.interval,
        auto_import_upower=not args.no_import,
        db_path=args.db,
    )
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    store = BatteryStore(db_path=args.db)
    snap = read_battery_snapshot()
    upower_info = get_upower_summary()
    since_ts = int(time.time()) - 7 * 86400
    samples = store.get_samples(since_ts=since_ts)
    data = compute_analytics(
        samples=samples,
        current_snapshot=snap.to_dict() if snap else None,
        upower_info=upower_info,
    )
    cur = data["current"]
    bl = data["kpis"]["battery_life"]
    ch = data["kpis"]["charging"]
    live = data["live"]

    print(f"Battery Tracker v{__version__}")
    if cur:
        pw = f"{cur['power_w']:.1f} W" if cur.get("power_w") is not None else "—"
        eta = f" ({_fmt_dur(live['eta_s'])} {live['eta_label']})" if live.get("eta_s") else ""
        print(f"  Now:            {cur['capacity']:.1f}% [{cur['status']}] • {pw}{eta}")
        if cur.get("energy_wh") is not None and cur.get("energy_full_wh") is not None:
            print(
                f"  Energy:         {cur['energy_wh']:.1f} / {cur['energy_full_wh']:.1f} Wh"
                f" (Health {cur.get('health_pct') or '—'}%, Cycles {cur.get('cycle_count') or '—'})"
            )
        if cur.get("charger_label"):
            print(f"  Charger:        {cur['charger_label']}")
    print("  7-Day Battery Life:")
    print(
        f"    Full (100%→0%): {_fmt_dur(bl['avg_full_runtime_s'])}"
        f"  |  Usable (80%→20%): {_fmt_dur(bl['avg_80_to_20_s'])}"
        f"  |  Avg draw: {bl['avg_discharge_w'] or '—'} W"
    )
    print("  7-Day Charging:")
    avg_w = f"{ch['avg_charge_w']:.1f} W" if ch.get("avg_charge_w") else "—"
    peak_w = f"{ch['peak_charge_w']:.1f} W" if ch.get("peak_charge_w") else "—"
    rate_p = f"{ch['avg_charge_pct_per_hr']:.0f}%/hr" if ch.get("avg_charge_pct_per_hr") else "—"
    print(
        f"    Avg speed: {avg_w} ({rate_p})  |  Peak: {peak_w}"
        f"  |  Sessions: {ch['total_charges']} ({ch['awake_charges']} awake, {ch['asleep_charges']} asleep)"
    )
    return 0


def cmd_import_upower(args: argparse.Namespace) -> int:
    store = BatteryStore(db_path=args.db)
    res = import_upower_history(store)
    print(f"UPower import: parsed={res.get('parsed', 0)}, inserted={res.get('inserted', 0)} ({res.get('device', '')})")
    return 0 if res.get("ok") else 1


def cmd_update(args: argparse.Namespace) -> int:
    store = BatteryStore(db_path=args.db)
    out_dir = Path(args.out) if args.out else WEB_DATA_DIR
    res = run_update(store, output_dir=out_dir, force_upower_sync=args.sync_upower)
    if args.verbose:
        print(
            f"Updated {len(res['files'])} files in {res['output_dir']} "
            f"(upower_inserted={res['upower_inserted']}, sleep_before={res['sleep_before_s']}s)"
        )
    return 0


def cmd_open(args: argparse.Namespace) -> int:
    # Prefer direct vhost URL when reachable, else local fallback
    if not args.local:
        try:
            with urllib.request.urlopen(f"{VHOST_URL}/data/dashboard-7d.json", timeout=1.5) as resp:
                if resp.status == 200:
                    _open_url(VHOST_URL)
                    return 0
        except Exception:
            pass

    local_url = f"http://{args.host}:{args.port}"
    try:
        with urllib.request.urlopen(f"{local_url}/api/health", timeout=1.5) as resp:
            if resp.status == 200:
                _open_url(local_url)
                return 0
    except Exception:
        pass

    print(
        f"Neither {VHOST_URL} nor {local_url} is reachable.\n"
        f"Run `battery-tracker serve --open` or `battery-tracker install-service --serve` to use the built-in server."
    )
    return 1


def cmd_install_service(args: argparse.Namespace) -> int:
    launcher = PROJECT_ROOT / "battery-tracker"
    watcher = PROJECT_ROOT / "battery-tracker-watch"
    systemd_dir = Path.home() / ".config" / "systemd" / "user"
    systemd_dir.mkdir(parents=True, exist_ok=True)
    service_path = systemd_dir / "battery-tracker.service"
    timer_path = systemd_dir / "battery-tracker.timer"
    watch_path = systemd_dir / "battery-tracker-watch.service"

    # Cleanly stop any prior mode before writing new unit files
    for unit in ("battery-tracker.timer", "battery-tracker-watch.service", "battery-tracker.service"):
        subprocess.run(
            ["systemctl", "--user", "disable", "--now", unit],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    # Install icon, desktop launcher, and ~/.local/bin symlink
    icon_dir = Path.home() / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps"
    icon_dir.mkdir(parents=True, exist_ok=True)
    icon_path = icon_dir / "battery-tracker.svg"
    icon_path.write_text(ICON_SVG, encoding="utf-8")

    apps_dir = Path.home() / ".local" / "share" / "applications"
    apps_dir.mkdir(parents=True, exist_ok=True)
    desktop_path = apps_dir / "battery-tracker.desktop"
    open_args = f"open --local --port {args.port}" if args.serve else "open"
    desktop_content = f"""[Desktop Entry]
Type=Application
Name=Battery Tracker
Comment=Track battery runtime and charging speed
Exec={launcher} {open_args}
Icon={icon_path}
Terminal=false
Categories=System;Utility;Monitor;
StartupNotify=true
"""
    desktop_path.write_text(desktop_content, encoding="utf-8")

    local_bin = Path.home() / ".local" / "bin"
    local_bin.mkdir(parents=True, exist_ok=True)
    bin_link = local_bin / "battery-tracker"
    if bin_link.is_symlink() or not bin_link.exists():
        if bin_link.is_symlink():
            bin_link.unlink()
        bin_link.symlink_to(launcher)

    if args.serve:
        for old in (timer_path, watch_path):
            if old.exists():
                old.unlink()
        service_content = f"""[Unit]
Description=Battery Tracker — Local Web Dashboard & Collector
After=graphical-session.target upower.service

[Service]
Type=simple
ExecStart={launcher} serve --host {args.host} --port {args.port} --interval {args.interval}
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
"""
        service_path.write_text(service_content, encoding="utf-8")
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "--user", "enable", "battery-tracker.service"], check=True)
        subprocess.run(["systemctl", "--user", "restart", "battery-tracker.service"], check=True)
        print(f"Installed systemd service:      {service_path}")
        print(f"Installed desktop app launcher: {desktop_path}")
        print(f"Dashboard URL:                  http://{args.host}:{args.port}")
        return 0

    service_content = f"""[Unit]
Description=Battery Tracker — Sample battery & refresh static dashboard data
After=upower.service

[Service]
Type=oneshot
ExecStart={launcher} update
"""
    timer_content = f"""[Unit]
Description=Battery Tracker — Low-power periodic snapshot timer

[Timer]
OnBootSec=1min
OnUnitActiveSec={args.every}
AccuracySec=5min
Persistent=true

[Install]
WantedBy=timers.target
"""
    watch_content = f"""[Unit]
Description=Battery Tracker — Event watcher (plug/unplug & sleep/wake)
After=upower.service

[Service]
Type=simple
ExecStart={watcher}
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
"""
    service_path.write_text(service_content, encoding="utf-8")
    timer_path.write_text(timer_content, encoding="utf-8")
    watch_path.write_text(watch_content, encoding="utf-8")

    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "--now", "battery-tracker.timer"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "--now", "battery-tracker-watch.service"], check=True)
    subprocess.run(["systemctl", "--user", "start", "battery-tracker.service"], check=True)

    print(f"Installed systemd oneshot service: {service_path}")
    print(f"Installed systemd timer ({args.every}):    {timer_path}")
    print(f"Installed D-Bus event watcher:     {watch_path}")
    print(f"Installed desktop app launcher:    {desktop_path}")
    print(f"Static data directory:             {WEB_DATA_DIR}")
    try:
        with urllib.request.urlopen(f"{VHOST_URL}/data/dashboard-7d.json", timeout=1.0) as resp:
            if resp.status == 200:
                print(f"Dashboard URL:                     {VHOST_URL}")
                return 0
    except Exception:
        pass
    print(
        f"Next step: serve {PROJECT_ROOT / 'web'} with Caddy/nginx "
        f"(e.g. `vhost link battery {PROJECT_ROOT} --static --root web`),\n"
        f"or re-run `battery-tracker install-service --serve` to use the built-in local server."
    )
    return 0


def cmd_uninstall_service(_args: argparse.Namespace) -> int:
    for unit in ("battery-tracker.timer", "battery-tracker-watch.service", "battery-tracker.service"):
        subprocess.run(
            ["systemctl", "--user", "disable", "--now", unit],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    for path in (
        Path.home() / ".config" / "systemd" / "user" / "battery-tracker.timer",
        Path.home() / ".config" / "systemd" / "user" / "battery-tracker-watch.service",
        Path.home() / ".config" / "systemd" / "user" / "battery-tracker.service",
        Path.home() / ".local" / "share" / "applications" / "battery-tracker.desktop",
        Path.home() / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps" / "battery-tracker.svg",
        Path.home() / ".local" / "bin" / "battery-tracker",
    ):
        if path.exists() or path.is_symlink():
            path.unlink()
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
    print("Uninstalled Battery Tracker timer, watcher, service, and desktop entry.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="battery-tracker", description="Linux Battery Life & Charging Tracker")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("--db", help="Custom SQLite database path")

    sub = p.add_subparsers(dest="command", required=True)

    sp_serve = sub.add_parser("serve", help="Run background collector and local web GUI server")
    sp_serve.add_argument("--host", default=DEFAULT_HOST)
    sp_serve.add_argument("--port", type=int, default=DEFAULT_PORT)
    sp_serve.add_argument("--interval", type=float, default=15.0, help="Polling interval in seconds")
    sp_serve.add_argument("--no-import", action="store_true", help="Skip initial UPower history import")
    sp_serve.add_argument("--open", action="store_true", help="Open dashboard in browser after starting")
    sp_serve.add_argument("-v", "--verbose", action="store_true")
    sp_serve.set_defaults(func=cmd_serve)

    sp_status = sub.add_parser("status", help="Show current battery & 7-day summary in terminal")
    sp_status.set_defaults(func=cmd_status)

    sp_import = sub.add_parser("import-upower", help="Sync historical data from UPower D-Bus")
    sp_import.set_defaults(func=cmd_import_upower)

    sp_update = sub.add_parser("update", help="Record one battery snapshot and regenerate static JSON/CSV files")
    sp_update.add_argument("--out", help="Output directory for generated static data files")
    sp_update.add_argument("--sync-upower", action="store_true", help="Force UPower D-Bus history sync")
    sp_update.add_argument("-v", "--verbose", action="store_true")
    sp_update.set_defaults(func=cmd_update)

    sp_open = sub.add_parser("open", help="Open the Battery Tracker web GUI")
    sp_open.add_argument("--host", default=DEFAULT_HOST)
    sp_open.add_argument("--port", type=int, default=DEFAULT_PORT)
    sp_open.add_argument("--local", action="store_true", help="Open local dev server instead of vhost")
    sp_open.set_defaults(func=cmd_open)

    sp_inst = sub.add_parser("install-service", help="Install event-driven watcher + systemd timer (or --serve daemon) + desktop launcher")
    sp_inst.add_argument("--every", default="30min", help="Static timer cadence (default: 30min)")
    sp_inst.add_argument("--serve", action="store_true", help="Run built-in local HTTP server instead of static timer mode")
    sp_inst.add_argument("--host", default=DEFAULT_HOST, help="Bind host for --serve mode")
    sp_inst.add_argument("--port", type=int, default=DEFAULT_PORT, help="Bind port for --serve mode")
    sp_inst.add_argument("--interval", type=float, default=60.0, help="Polling interval in seconds for --serve mode")
    sp_inst.set_defaults(func=cmd_install_service)

    sp_uninst = sub.add_parser("uninstall-service", help="Stop and remove systemd user service")
    sp_uninst.set_defaults(func=cmd_uninstall_service)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
