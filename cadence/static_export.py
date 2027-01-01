"""Static snapshot collector & generator for zero-daemon Caddy serving."""

from __future__ import annotations

import csv
import io
import json
import os
import time
from pathlib import Path
from typing import Any

from . import __version__
from .ai_usage import compute_ai_usage_analytics, sync_antigravity_usage
from .analytics import compute_analytics
from .sensors import get_clock_pair, get_upower_summary, read_battery_snapshot
from .storage import BatteryStore
from .system_analytics import compute_system_analytics
from .system_info import read_hardware_info, read_system_snapshot
from .upower_import import import_upower_history
from .wellbeing import compute_wellbeing_analytics

RANGES: dict[str, int | None] = {
    "24h": 24 * 3600,
    "7d": 7 * 86400,
    "30d": 30 * 86400,
    "all": None,
}

CSV_FIELDS = [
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


def _get_boot_id() -> str:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def record_oneshot_sample(
    store: BatteryStore,
    force_upower_sync: bool = False,
    hw_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Record a single live battery + system health sample with exact cross-run suspend detection."""
    now = int(time.time())
    boot_id = _get_boot_id()
    bt, mono = get_clock_pair()

    prev_boot = store.get_meta("last_boot_id") or ""
    prev_bt_s = store.get_meta("last_boottime")
    prev_mono_s = store.get_meta("last_mono")
    prev_status = store.get_meta("last_status")

    sleep_before_s = 0.0
    rebooted = bool(prev_boot and boot_id and prev_boot != boot_id)

    if not rebooted and prev_bt_s and prev_mono_s:
        try:
            prev_bt = float(prev_bt_s)
            prev_mono = float(prev_mono_s)
            if bt >= prev_bt and mono >= prev_mono:
                gap = (bt - prev_bt) - (mono - prev_mono)
                if gap >= 15.0:
                    sleep_before_s = round(gap, 1)
        except ValueError:
            pass

    snap = read_battery_snapshot()
    sample_dict: dict[str, Any] | None = None
    status_changed = False

    if snap is not None:
        sample_dict = snap.to_dict()
        sample_dict["sleep_before_s"] = sleep_before_s
        sample_dict["source"] = "live"
        store.insert_live_sample(sample_dict)
        status_changed = prev_status is not None and prev_status != snap.status
        store.set_meta("last_status", snap.status)

    store.set_meta("last_boot_id", boot_id)
    store.set_meta("last_boottime", f"{bt:.3f}")
    store.set_meta("last_mono", f"{mono:.3f}")

    # Sync UPower history on every tick (timer runs infrequently, e.g. every 30min,
    # letting upowerd handle continuous low-power tracking with zero extra polling)
    res = import_upower_history(store)
    imported = int(res.get("inserted") or 0)
    store.set_meta("last_upower_import_ts", str(now))

    return {
        "sample": sample_dict,
        "sleep_before_s": sleep_before_s,
        "rebooted": rebooted,
        "upower_inserted": imported,
    }


def export_static_data(
    store: BatteryStore,
    output_dir: Path,
    current_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate static dashboard JSON files for every time range."""
    output_dir.mkdir(parents=True, exist_ok=True)
    now = int(time.time())
    if current_snapshot is None:
        snap = read_battery_snapshot()
        current_snapshot = snap.to_dict() if snap else None

    upower_info = get_upower_summary()
    stats = store.get_stats()
    sync_antigravity_usage(store)

    written: list[str] = []
    for range_key, span in RANGES.items():
        since_ts = (now - span) if span is not None else None
        samples = store.get_samples(since_ts=since_ts)
        payload = compute_analytics(
            samples=samples,
            current_snapshot=current_snapshot,
            upower_info=upower_info,
        )
        payload["wellbeing"] = compute_wellbeing_analytics(since_ts=since_ts, now_ts=now)
        payload["ai_usage"] = compute_ai_usage_analytics(store, since_ts=since_ts, sync=False)
        payload["range"] = range_key
        payload["stats"] = stats
        payload["generated_ts"] = now
        payload["version"] = __version__

        json_path = output_dir / f"dashboard-{range_key}.json"
        _atomic_write_bytes(json_path, json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        written.append(json_path.name)

    return {"ok": True, "output_dir": str(output_dir), "files": written, "generated_ts": now}


def run_update(
    store: BatteryStore,
    output_dir: Path,
    force_upower_sync: bool = False,
) -> dict[str, Any]:
    """Collect a fresh sample, sync UPower as needed, and regenerate static files."""
    rec = record_oneshot_sample(store, force_upower_sync=force_upower_sync)
    exp = export_static_data(
        store,
        output_dir,
        current_snapshot=rec["sample"],
    )
    return {**rec, **exp}
