"""Longitudinal analytics for thermals, power profiles, storage health, memory, and boots."""

from __future__ import annotations

from collections import Counter
from typing import Any


def _downsample(items: list[dict[str, Any]], max_points: int = 240) -> list[dict[str, Any]]:
    if len(items) <= max_points:
        return items
    step = (len(items) - 1) / (max_points - 1)
    out: list[dict[str, Any]] = []
    last_idx = -1
    for i in range(max_points):
        idx = int(round(i * step))
        if idx != last_idx:
            out.append(items[idx])
            last_idx = idx
    return out


def _avg(vals: list[float]) -> float | None:
    return round(sum(vals) / len(vals), 1) if vals else None


def compute_system_analytics(
    system_samples: list[dict[str, Any]],
    current_system: dict[str, Any] | None = None,
    hardware: dict[str, Any] | None = None,
    events: list[dict[str, Any]] | None = None,
    battery_samples: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute calm, non-realtime longitudinal machine health & history analytics."""
    hw = hardware or {}
    cur = current_system or (system_samples[-1] if system_samples else None)

    # Ensure current snapshot is reflected even on first run before multiple history rows exist
    series = list(system_samples)
    if cur and (not series or int(series[-1]["ts"]) < int(cur["ts"])):
        series.append(cur)

    # Map battery charging state by nearest timestamp (within 10 min) for thermal correlation
    bat_by_ts: list[tuple[int, int]] = []
    if battery_samples:
        for b in battery_samples:
            ac = b.get("ac_online")
            if ac is not None:
                bat_by_ts.append((int(b["ts"]), int(ac)))

    def _is_ac_at(ts: int) -> bool | None:
        if not bat_by_ts:
            return None
        # Binary search nearest
        lo, hi = 0, len(bat_by_ts) - 1
        while lo < hi:
            mid = (lo + hi) // 2
            if bat_by_ts[mid][0] < ts:
                lo = mid + 1
            else:
                hi = mid
        best_ts, best_ac = bat_by_ts[lo]
        if lo > 0 and abs(bat_by_ts[lo - 1][0] - ts) < abs(best_ts - ts):
            best_ts, best_ac = bat_by_ts[lo - 1]
        if abs(best_ts - ts) <= 600:
            return bool(best_ac)
        return None

    cpu_temps: list[float] = []
    nvme_temps: list[float] = []
    wifi_temps: list[float] = []
    fan_rpms: list[int] = []
    cpu_on_ac: list[float] = []
    cpu_on_bat: list[float] = []
    mem_used_pcts: list[float] = []
    mem_used_gbs: list[float] = []
    profile_counts: Counter[str] = Counter()

    thermal_timeline: list[dict[str, Any]] = []
    storage_timeline: list[dict[str, Any]] = []

    for s in series:
        ts = int(s["ts"])
        ct = s.get("cpu_temp_c")
        nt = s.get("nvme_temp_c")
        wt = s.get("wifi_temp_c")
        rpm = s.get("fan_rpm")
        prof = s.get("power_profile")

        if ct is not None:
            ctf = float(ct)
            cpu_temps.append(ctf)
            ac_state = _is_ac_at(ts)
            if ac_state is True:
                cpu_on_ac.append(ctf)
            elif ac_state is False:
                cpu_on_bat.append(ctf)
        if nt is not None:
            nvme_temps.append(float(nt))
        if wt is not None:
            wifi_temps.append(float(wt))
        if rpm is not None:
            fan_rpms.append(int(rpm))
        if prof:
            profile_counts[str(prof)] += 1

        mu = s.get("mem_used_mb")
        mt = s.get("mem_total_mb")
        if mu is not None and mt and float(mt) > 0:
            mem_used_gbs.append(round(float(mu) / 1024.0, 2))
            mem_used_pcts.append(round((float(mu) / float(mt)) * 100.0, 1))

        if ct is not None or nt is not None or wt is not None:
            thermal_timeline.append(
                {
                    "ts": ts,
                    "cpu_temp_c": ct,
                    "nvme_temp_c": nt,
                    "wifi_temp_c": wt,
                    "fan_rpm": rpm,
                    "power_profile": prof,
                }
            )

        if s.get("disk_used_gb") is not None:
            storage_timeline.append(
                {
                    "ts": ts,
                    "disk_used_gb": s.get("disk_used_gb"),
                    "disk_total_gb": s.get("disk_total_gb"),
                    "disk_pct": s.get("disk_pct"),
                    "nvme_tbw_gb": s.get("nvme_tbw_gb"),
                }
            )

    # Power profile breakdown
    total_prof = sum(profile_counts.values())
    power_profiles: list[dict[str, Any]] = []
    for name, count in profile_counts.most_common():
        power_profiles.append(
            {
                "profile": name,
                "samples": count,
                "share_pct": round((count / total_prof) * 100.0, 1) if total_prof else 0.0,
            }
        )

    # Storage growth delta over range
    disk_delta_gb: float | None = None
    tbw_delta_gb: float | None = None
    if len(storage_timeline) >= 2:
        first_d = storage_timeline[0].get("disk_used_gb")
        last_d = storage_timeline[-1].get("disk_used_gb")
        if first_d is not None and last_d is not None:
            disk_delta_gb = round(float(last_d) - float(first_d), 1)
        first_tbw = next((p["nvme_tbw_gb"] for p in storage_timeline if p.get("nvme_tbw_gb") is not None), None)
        last_tbw = next((p["nvme_tbw_gb"] for p in reversed(storage_timeline) if p.get("nvme_tbw_gb") is not None), None)
        if first_tbw is not None and last_tbw is not None:
            tbw_delta_gb = round(float(last_tbw) - float(first_tbw), 1)

    uptime_s = cur.get("uptime_s") if cur else None
    awake_uptime_s = cur.get("awake_uptime_s") if cur else None
    sleep_uptime_s = (
        round(max(0.0, float(uptime_s) - float(awake_uptime_s)), 1)
        if uptime_s is not None and awake_uptime_s is not None
        else None
    )

    return {
        "current": cur,
        "hardware": hw,
        "thermals": {
            "cpu_avg_c": _avg(cpu_temps),
            "cpu_min_c": round(min(cpu_temps), 1) if cpu_temps else None,
            "cpu_max_c": round(max(cpu_temps), 1) if cpu_temps else None,
            "cpu_on_ac_avg_c": _avg(cpu_on_ac),
            "cpu_on_battery_avg_c": _avg(cpu_on_bat),
            "nvme_avg_c": _avg(nvme_temps),
            "nvme_max_c": round(max(nvme_temps), 1) if nvme_temps else None,
            "wifi_avg_c": _avg(wifi_temps),
            "fan_peak_rpm": max(fan_rpms) if fan_rpms else None,
            "fan_active_pct": round(
                (sum(1 for r in fan_rpms if r > 0) / len(fan_rpms)) * 100.0, 1
            )
            if fan_rpms
            else None,
            "timeline": _downsample(thermal_timeline, max_points=240),
        },
        "power_profiles": power_profiles,
        "storage": {
            "mounts": hw.get("mounts") or [],
            "drives": hw.get("drives") or [],
            "nvme_smart": hw.get("nvme_smart") or [],
            "disk_delta_gb": disk_delta_gb,
            "tbw_delta_gb": tbw_delta_gb,
            "timeline": _downsample(storage_timeline, max_points=180),
        },
        "memory": {
            "current_used_gb": round(float(cur["mem_used_mb"]) / 1024.0, 1)
            if cur and cur.get("mem_used_mb") is not None
            else None,
            "total_gb": round(float(cur["mem_total_mb"]) / 1024.0, 1)
            if cur and cur.get("mem_total_mb") is not None
            else (
                round(float(hw["mem_total_mb"]) / 1024.0, 1)
                if hw.get("mem_total_mb") is not None
                else None
            ),
            "swap_total_gb": round(float(hw["swap_total_mb"]) / 1024.0, 1)
            if hw.get("swap_total_mb") is not None
            else None,
            "avg_used_gb": _avg(mem_used_gbs),
            "peak_used_gb": round(max(mem_used_gbs), 1) if mem_used_gbs else None,
            "avg_used_pct": _avg(mem_used_pcts),
        },
        "uptime": {
            "total_s": uptime_s,
            "awake_s": awake_uptime_s,
            "sleep_s": sleep_uptime_s,
            "boot_timing": hw.get("boot_timing"),
            "recent_boots": hw.get("recent_boots") or [],
        },
        "events": events or [],
        "sample_count": len(system_samples),
    }
