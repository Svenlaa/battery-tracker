"""Linux power supply sensor reader (/sys/class/power_supply + UPower metadata)."""

from __future__ import annotations

import os
import re
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

SYSFS_POWER_SUPPLY = Path("/sys/class/power_supply")


@dataclass(slots=True)
class BatterySnapshot:
    ts: int
    status: str
    capacity: float
    energy_wh: float | None
    energy_full_wh: float | None
    energy_design_wh: float | None
    power_w: float | None
    voltage_v: float | None
    ac_online: int
    charger_label: str | None
    charger_max_w: float | None
    charge_mode: str | None
    cycle_count: int | None
    health_pct: float | None
    manufacturer: str | None
    model_name: str | None
    technology: str | None
    charge_threshold_pct: int | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _read_int(path: Path) -> int | None:
    raw = _read_text(path)
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _parse_active_bracketed(raw: str | None) -> str | None:
    """Parse sysfs fields like 'Fast Standard [Long_Life]' -> 'Long_Life'."""
    if not raw:
        return None
    m = re.search(r"\[([^\]]+)\]", raw)
    if m:
        return m.group(1)
    return raw.strip() or None


def _detect_charger(base: Path = SYSFS_POWER_SUPPLY) -> tuple[int, str | None, float | None]:
    """Return (ac_online, charger_label, charger_max_w)."""
    ac_online = 0
    best_label: str | None = None
    best_max_w: float | None = None

    if not base.exists():
        return 0, None, None

    entries = sorted(base.iterdir(), key=lambda p: p.name)
    for dev in entries:
        dev_type = _read_text(dev / "type")
        if not dev_type or dev_type == "Battery":
            continue

        online = _read_int(dev / "online") or 0
        if online:
            ac_online = 1

        # USB-C PD / PPS supplies expose voltage_max & current_max (or _now)
        v_max = _read_int(dev / "voltage_max") or 0
        i_max = _read_int(dev / "current_max") or 0
        v_now = _read_int(dev / "voltage_now") or 0
        i_now = _read_int(dev / "current_now") or 0

        max_w = (v_max * i_max) / 1e12 if (v_max > 0 and i_max > 0) else None
        now_w = (v_now * i_now) / 1e12 if (v_now > 0 and i_now > 0) else None
        watt = max_w or now_w

        if online:
            usb_type = _parse_active_bracketed(_read_text(dev / "usb_type"))
            if "ucsi" in dev.name.lower() or dev_type.startswith("USB"):
                port_match = re.search(r":(\d+)$", dev.name)
                port_suffix = f" Port {int(port_match.group(1))}" if port_match else ""
                proto = f"USB-C {usb_type}" if usb_type and usb_type != "C" else "USB-C"
                w_str = f" {watt:.0f}W" if watt and watt >= 1.0 else ""
                label = f"{proto}{w_str}{port_suffix}".strip()
                # Prefer USB-C PD detail over generic ADP1 label
                if best_label is None or "AC" in best_label or (watt or 0) > (best_max_w or 0):
                    best_label = label
                    best_max_w = round(watt, 1) if watt else best_max_w
            else:
                if best_label is None:
                    best_label = f"AC Adapter ({dev.name})"
                    if watt:
                        best_max_w = round(watt, 1)

    return ac_online, best_label, best_max_w


def read_battery_snapshot(base: Path = SYSFS_POWER_SUPPLY) -> BatterySnapshot | None:
    """Read current battery & charger state from Linux sysfs."""
    if not base.exists():
        return None

    batteries: list[Path] = []
    for dev in sorted(base.iterdir(), key=lambda p: p.name):
        if _read_text(dev / "type") == "Battery":
            present = _read_int(dev / "present")
            if present is None or present == 1:
                batteries.append(dev)

    if not batteries:
        return None

    total_energy_wh = 0.0
    total_full_wh = 0.0
    total_design_wh = 0.0
    total_power_w = 0.0
    has_energy = False
    has_full = False
    has_design = False
    has_power = False

    voltages: list[float] = []
    capacities: list[float] = []
    statuses: list[str] = []

    primary = batteries[0]
    for bat in batteries:
        status = _read_text(bat / "status") or "Unknown"
        statuses.append(status)

        v_uv = _read_int(bat / "voltage_now")
        v_min_uv = _read_int(bat / "voltage_min_design")
        v = (v_uv / 1e6) if (v_uv and v_uv > 0) else ((v_min_uv / 1e6) if (v_min_uv and v_min_uv > 0) else None)
        if v:
            voltages.append(v)

        e_now = _read_int(bat / "energy_now")
        e_full = _read_int(bat / "energy_full")
        e_design = _read_int(bat / "energy_full_design")
        p_now = _read_int(bat / "power_now")

        # Fallback for batteries exposing charge_* (µAh) and current_now (µA)
        if e_now is None:
            c_now = _read_int(bat / "charge_now")
            if c_now is not None and v is not None:
                e_now = int(c_now * v)
        if e_full is None:
            c_full = _read_int(bat / "charge_full")
            if c_full is not None and v is not None:
                e_full = int(c_full * v)
        if e_design is None:
            c_design = _read_int(bat / "charge_full_design")
            if c_design is not None and v is not None:
                e_design = int(c_design * v)
        if p_now is None:
            i_now = _read_int(bat / "current_now")
            if i_now is not None and v is not None:
                p_now = int(abs(i_now) * v)

        if e_now is not None:
            total_energy_wh += e_now / 1e6
            has_energy = True
        if e_full is not None and e_full > 0:
            total_full_wh += e_full / 1e6
            has_full = True
        if e_design is not None and e_design > 0:
            total_design_wh += e_design / 1e6
            has_design = True
        if p_now is not None:
            total_power_w += abs(p_now) / 1e6
            has_power = True

        cap = _read_int(bat / "capacity")
        if cap is not None:
            capacities.append(float(cap))

    # Derive combined status
    if "Charging" in statuses:
        combined_status = "Charging"
    elif "Discharging" in statuses:
        combined_status = "Discharging"
    elif "Full" in statuses:
        combined_status = "Full"
    elif "Not charging" in statuses:
        combined_status = "Not charging"
    else:
        combined_status = statuses[0]

    # Prefer precise energy ratio when available, clamped to 0..100
    if has_energy and has_full and total_full_wh > 0:
        capacity_pct = round(min(100.0, max(0.0, (total_energy_wh / total_full_wh) * 100.0)), 2)
    elif capacities:
        capacity_pct = round(sum(capacities) / len(capacities), 2)
    else:
        capacity_pct = 0.0

    health_pct = None
    if has_full and has_design and total_design_wh > 0:
        health_pct = round((total_full_wh / total_design_wh) * 100.0, 1)

    ac_online, charger_label, charger_max_w = _detect_charger(base)

    # Read metadata from primary battery
    charge_mode = _parse_active_bracketed(_read_text(primary / "charge_types"))
    if not charge_mode:
        charge_mode = _read_text(primary / "charge_type")
    cycle_count = _read_int(primary / "cycle_count")
    manufacturer = _read_text(primary / "manufacturer")
    model_name = _read_text(primary / "model_name")
    technology = _read_text(primary / "technology")
    threshold = _read_int(primary / "charge_control_end_threshold")

    return BatterySnapshot(
        ts=int(time.time()),
        status=combined_status,
        capacity=capacity_pct,
        energy_wh=round(total_energy_wh, 3) if has_energy else None,
        energy_full_wh=round(total_full_wh, 3) if has_full else None,
        energy_design_wh=round(total_design_wh, 3) if has_design else None,
        power_w=round(total_power_w, 3) if has_power else None,
        voltage_v=round(sum(voltages) / len(voltages), 3) if voltages else None,
        ac_online=ac_online,
        charger_label=charger_label,
        charger_max_w=charger_max_w,
        charge_mode=charge_mode,
        cycle_count=cycle_count,
        health_pct=health_pct,
        manufacturer=manufacturer,
        model_name=model_name,
        technology=technology,
        charge_threshold_pct=threshold,
    )


def get_upower_summary() -> dict[str, Any]:
    """Query `upower -i` for supplementary metadata (e.g., charge threshold, strategy)."""
    info: dict[str, Any] = {}
    try:
        devs = subprocess.check_output(["upower", "-e"], text=True, timeout=3).splitlines()
        bat_dev = next((d.strip() for d in devs if "battery_" in d), None)
        if not bat_dev:
            return info
        out = subprocess.check_output(["upower", "-i", bat_dev], text=True, timeout=3)
        info["upower_path"] = bat_dev
        for line in out.splitlines():
            if ":" not in line:
                continue
            k, v = line.split(":", 1)
            k = k.strip().lower().replace(" ", "_")
            v = v.strip()
            if k in {
                "charge-threshold-enabled",
                "charge-strategy",
                "time_to_empty",
                "time_to_full",
                "vendor",
                "model",
                "charge-cycles",
                "capacity",
            }:
                info[k.replace("-", "_")] = v
    except (OSError, subprocess.SubprocessError):
        pass
    return info


def get_clock_pair() -> tuple[float, float]:
    """Return (boottime_s, monotonic_s).

    On Linux, CLOCK_BOOTTIME advances during suspend while CLOCK_MONOTONIC does not,
    so `(bt1 - bt0) - (mono1 - mono0)` yields exact suspend duration.
    """
    mono = time.monotonic()
    try:
        boottime = time.clock_gettime(time.CLOCK_BOOTTIME)
    except (AttributeError, OSError):
        boottime = time.time()
    return boottime, mono


def get_default_data_dir() -> Path:
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else (Path.home() / ".local" / "share")
    return base / "battery-tracker"
