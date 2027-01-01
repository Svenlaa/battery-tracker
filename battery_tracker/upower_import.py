"""Import existing battery history from UPower over system D-Bus (no root needed)."""

from __future__ import annotations

import bisect
import re
import subprocess
from typing import Any

from .sensors import read_battery_snapshot
from .storage import BatteryStore

# UPower DeviceState enum:
# 0: Unknown (often reboot/gap marker with value 0.0)
# 1: Charging
# 2: Discharging
# 3: Empty
# 4: Fully charged
# 5: Pending charge (e.g., plugged in at charge threshold)
# 6: Pending discharge
UPOWER_STATE_MAP = {
    1: "Charging",
    2: "Discharging",
    3: "Discharging",
    4: "Full",
    5: "Not charging",
    6: "Discharging",
}

TUPLE_RE = re.compile(r"\((?:uint32\s+)?(\d+),\s*([0-9.eE+-]+),\s*(?:uint32\s+)?(\d+)\)")


def find_upower_battery_path() -> str | None:
    try:
        out = subprocess.check_output(["upower", "-e"], text=True, timeout=4)
        for line in out.splitlines():
            line = line.strip()
            if "battery_" in line:
                return line
    except (OSError, subprocess.SubprocessError):
        pass
    return "/org/freedesktop/UPower/devices/battery_BAT0"


def _fetch_upower_series(
    device_path: str,
    kind: str,
    timespan_s: int = 2592000,
    resolution: int = 100000,
) -> list[tuple[int, float, int]]:
    try:
        out = subprocess.check_output(
            [
                "gdbus",
                "call",
                "--system",
                "--dest",
                "org.freedesktop.UPower",
                "--object-path",
                device_path,
                "--method",
                "org.freedesktop.UPower.Device.GetHistory",
                kind,
                str(timespan_s),
                str(resolution),
            ],
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return []

    pts: list[tuple[int, float, int]] = []
    for ts_s, val_s, st_s in TUPLE_RE.findall(out):
        pts.append((int(ts_s), float(val_s), int(st_s)))
    pts.sort(key=lambda x: (x[0], x[2]))
    return pts


def _nearest_value(
    timestamps: list[int],
    values: list[float],
    target_ts: int,
    max_delta_s: int = 90,
) -> float | None:
    if not timestamps:
        return None
    idx = bisect.bisect_left(timestamps, target_ts)
    best_val: float | None = None
    best_diff = max_delta_s + 1
    for cand in (idx - 1, idx):
        if 0 <= cand < len(timestamps):
            diff = abs(timestamps[cand] - target_ts)
            if diff < best_diff:
                best_diff = diff
                best_val = values[cand]
    return best_val


def _interpolate_capacity(
    charge_pts: list[tuple[int, float, int]],
    charge_ts: list[int],
    target_ts: int,
    target_state: int,
    reboot_ts: set[int],
) -> float | None:
    """Interpolate battery % for a rate sample within the same contiguous state segment."""
    if not charge_pts:
        return None
    idx = bisect.bisect_left(charge_ts, target_ts)
    if idx < len(charge_pts) and charge_ts[idx] == target_ts:
        return charge_pts[idx][1]

    left = charge_pts[idx - 1] if idx > 0 else None
    right = charge_pts[idx] if idx < len(charge_pts) else None

    # Prefer linear interpolation if both neighbors exist, share state, are within 20 min,
    # and have no reboot marker strictly between them.
    if (
        left is not None
        and right is not None
        and left[2] == right[2] == target_state
        and 0 < (right[0] - left[0]) <= 1200
        and not any(left[0] < r <= right[0] for r in reboot_ts)
    ):
        frac = (target_ts - left[0]) / (right[0] - left[0])
        return round(left[1] + frac * (right[1] - left[1]), 2)

    # Otherwise use nearest same-state neighbor within 10 minutes
    candidates = []
    if left is not None and left[2] == target_state and (target_ts - left[0]) <= 600:
        candidates.append((target_ts - left[0], left[1]))
    if right is not None and right[2] == target_state and (right[0] - target_ts) <= 600:
        candidates.append((right[0] - target_ts, right[1]))
    if candidates:
        candidates.sort(key=lambda x: x[0])
        return candidates[0][1]
    return None


def parse_upower_history(
    charge_raw: list[tuple[int, float, int]],
    rate_raw: list[tuple[int, float, int]],
    voltage_raw: list[tuple[int, float, int]],
    energy_full_wh: float | None = None,
    energy_design_wh: float | None = None,
    charge_mode: str | None = None,
) -> list[dict[str, Any]]:
    """Merge UPower charge, rate, and voltage series into normalized samples."""
    reboot_ts: set[int] = set()

    # Deduplicate same-timestamp records, keeping valid non-zero states over state=0 markers
    charge_by_ts: dict[int, tuple[int, float, int]] = {}
    for ts, val, st in charge_raw:
        if st == 0:
            reboot_ts.add(ts)
            continue
        if st not in UPOWER_STATE_MAP:
            continue
        charge_by_ts[ts] = (ts, min(100.0, max(0.0, val)), st)

    rate_by_ts: dict[int, tuple[int, float, int]] = {}
    for ts, val, st in rate_raw:
        if st == 0:
            reboot_ts.add(ts)
            continue
        if st not in UPOWER_STATE_MAP:
            continue
        rate_by_ts[ts] = (ts, max(0.0, val), st)

    volt_by_ts: dict[int, float] = {}
    for ts, val, st in voltage_raw:
        if st != 0 and val > 0:
            volt_by_ts[ts] = val

    charge_pts = sorted(charge_by_ts.values(), key=lambda x: x[0])
    rate_pts = sorted(rate_by_ts.values(), key=lambda x: x[0])

    charge_ts = [p[0] for p in charge_pts]
    rate_ts = [p[0] for p in rate_pts]
    rate_vals = [p[1] for p in rate_pts]
    volt_ts = sorted(volt_by_ts.keys())
    volt_vals = [volt_by_ts[t] for t in volt_ts]

    merged: dict[int, dict[str, Any]] = {}

    def _build_row(ts: int, cap: float, st: int, power_w: float | None, volt_v: float | None) -> dict[str, Any]:
        status = UPOWER_STATE_MAP[st]
        ac_online = 1 if status in ("Charging", "Full", "Not charging") else 0
        e_wh = round((cap / 100.0) * energy_full_wh, 3) if energy_full_wh else None
        return {
            "ts": ts,
            "status": status,
            "capacity": round(cap, 2),
            "energy_wh": e_wh,
            "energy_full_wh": energy_full_wh,
            "energy_design_wh": energy_design_wh,
            "power_w": round(power_w, 3) if power_w is not None else None,
            "voltage_v": round(volt_v, 3) if volt_v is not None else None,
            "ac_online": ac_online,
            "charger_label": None,
            "charger_max_w": None,
            "charge_mode": charge_mode,
            "cycle_count": None,
            "sleep_before_s": 0.0,
            "source": "upower",
        }

    # 1. Include every valid charge point verbatim
    for ts, cap, st in charge_pts:
        pw = _nearest_value(rate_ts, rate_vals, ts, max_delta_s=90)
        vv = _nearest_value(volt_ts, volt_vals, ts, max_delta_s=90)
        merged[ts] = _build_row(ts, cap, st, pw, vv)

    # 2. Enrich with rate points (every 30s during charging, >=60s spacing during discharging)
    last_added_discharge_ts = -1
    for ts, pw, st in rate_pts:
        if ts in merged:
            continue
        if st != 1 and (ts - last_added_discharge_ts) < 55:
            continue
        cap = _interpolate_capacity(charge_pts, charge_ts, ts, st, reboot_ts)
        if cap is None:
            continue
        vv = _nearest_value(volt_ts, volt_vals, ts, max_delta_s=90)
        merged[ts] = _build_row(ts, cap, st, pw, vv)
        if st != 1:
            last_added_discharge_ts = ts

    samples = [merged[t] for t in sorted(merged.keys())]

    # Infer sleep/off gaps for imported UPower samples.
    # Older UPower history buckets rate samples every ~8-12 min while awake, so only
    # gaps >= 20 min (1200s) without any sample are classified as suspend/off intervals.
    for prev, curr in zip(samples, samples[1:]):
        gap = curr["ts"] - prev["ts"]
        if gap >= 1200:
            curr["sleep_before_s"] = float(gap)

    return samples


def import_upower_history(store: BatteryStore, timespan_s: int = 2592000) -> dict[str, Any]:
    """Fetch history from UPower over D-Bus and persist into SQLite."""
    dev_path = find_upower_battery_path()
    if not dev_path:
        return {"ok": False, "imported": 0, "reason": "No UPower battery found"}

    snap = read_battery_snapshot()
    charge_raw = _fetch_upower_series(dev_path, "charge", timespan_s=timespan_s)
    rate_raw = _fetch_upower_series(dev_path, "rate", timespan_s=timespan_s)
    voltage_raw = _fetch_upower_series(dev_path, "voltage", timespan_s=timespan_s)

    samples = parse_upower_history(
        charge_raw=charge_raw,
        rate_raw=rate_raw,
        voltage_raw=voltage_raw,
        energy_full_wh=snap.energy_full_wh if snap else None,
        energy_design_wh=snap.energy_design_wh if snap else None,
        charge_mode=snap.charge_mode if snap else None,
    )
    inserted = store.insert_imported_samples(samples)
    return {
        "ok": True,
        "device": dev_path,
        "parsed": len(samples),
        "inserted": inserted,
    }
