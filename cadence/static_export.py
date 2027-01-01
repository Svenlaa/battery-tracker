"""Dashboard payload builder and static snapshot generator."""

from __future__ import annotations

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
from .upower_import import import_upower_history
from .wellbeing import compute_wellbeing_analytics

RANGES: dict[str, int | None] = {
    "24h": 24 * 3600,
    "7d": 7 * 86400,
    "30d": 30 * 86400,
    "all": None,
}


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


def build_dashboard_payload(
    store: BatteryStore,
    range_key: str,
    *,
    now_ts: int | None = None,
    current_snapshot: dict[str, Any] | None = None,
    upower_info: dict[str, Any] | None = None,
    stats: dict[str, Any] | None = None,
    sync_ai: bool = False,
    precomputed_quota: dict[str, Any] | None = None,
    precomputed_conv_meta: dict[str, dict[str, str | None]] | None = None,
) -> dict[str, Any]:
    """Assemble the unified dashboard JSON payload for a given time range."""
    key = range_key.lower() if range_key.lower() in RANGES else "7d"
    now = int(now_ts if now_ts is not None else time.time())
    span = RANGES[key]
    since_ts = (now - span) if span is not None else None

    samples = store.get_samples(since_ts=since_ts)
    payload = compute_analytics(
        samples=samples,
        current_snapshot=current_snapshot,
        upower_info=upower_info,
    )
    payload["wellbeing"] = compute_wellbeing_analytics(since_ts=since_ts, now_ts=now)
    payload["ai_usage"] = compute_ai_usage_analytics(
        store,
        since_ts=since_ts,
        sync=sync_ai,
        precomputed_quota=precomputed_quota,
        precomputed_conv_meta=precomputed_conv_meta,
    )
    payload["range"] = key
    payload["stats"] = stats if stats is not None else store.get_stats()
    payload["generated_ts"] = now
    payload["version"] = __version__
    return payload


def record_oneshot_sample(store: BatteryStore) -> dict[str, Any]:
    """Record a single live battery sample with cross-run suspend detection and UPower sync."""
    boot_id = _get_boot_id()
    bt, mono = get_clock_pair()

    prev_boot = store.get_meta("last_boot_id") or ""
    prev_bt_s = store.get_meta("last_boottime")
    prev_mono_s = store.get_meta("last_mono")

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
    if snap is not None:
        sample_dict = snap.to_dict()
        sample_dict["sleep_before_s"] = sleep_before_s
        sample_dict["source"] = "live"
        store.insert_live_sample(sample_dict)

    store.set_meta("last_boot_id", boot_id)
    store.set_meta("last_boottime", f"{bt:.3f}")
    store.set_meta("last_mono", f"{mono:.3f}")

    res = import_upower_history(store)
    return {
        "sample": sample_dict,
        "sleep_before_s": sleep_before_s,
        "upower_inserted": int(res.get("inserted") or 0),
    }


def export_static_data(
    store: BatteryStore,
    output_dir: Path,
    current_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate static dashboard JSON files for every time range."""
    from .ai_usage import build_quota_with_forecasts, default_antigravity_dir, read_conversation_metadata

    output_dir.mkdir(parents=True, exist_ok=True)
    now = int(time.time())
    if current_snapshot is None:
        snap = read_battery_snapshot()
        current_snapshot = snap.to_dict() if snap else None

    upower_info = get_upower_summary()
    stats = store.get_stats()
    sync_antigravity_usage(store)
    quota = build_quota_with_forecasts(store, now_ts=now)
    conv_meta = read_conversation_metadata(default_antigravity_dir())

    written: list[str] = []
    for range_key in RANGES:
        payload = build_dashboard_payload(
            store,
            range_key,
            now_ts=now,
            current_snapshot=current_snapshot,
            upower_info=upower_info,
            stats=stats,
            sync_ai=False,
            precomputed_quota=quota,
            precomputed_conv_meta=conv_meta,
        )
        json_path = output_dir / f"dashboard-{range_key}.json"
        _atomic_write_bytes(json_path, json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        written.append(json_path.name)

    return {"ok": True, "output_dir": str(output_dir), "files": written, "generated_ts": now}


def run_update(store: BatteryStore, output_dir: Path) -> dict[str, Any]:
    """Collect a fresh sample, sync UPower, and regenerate static files."""
    rec = record_oneshot_sample(store)
    exp = export_static_data(store, output_dir, current_snapshot=rec["sample"])
    return {**rec, **exp}
