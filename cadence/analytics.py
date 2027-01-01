"""Battery session segmentation, runtime projection, and charging speed analytics."""

from __future__ import annotations

import datetime as _dt
from collections import Counter
from typing import Any

# Thresholds for gap / noise handling
SLEEP_GAP_FALLBACK_S = 1200.0      # Gap (>= 20 min) without explicit sleep_before_s treated as suspend/off
LIVE_SLEEP_MIN_S = 60.0            # Minimum CLOCK_BOOTTIME - CLOCK_MONOTONIC delta treated as sleep
SLEEP_CHARGE_MIN_DELTA_PCT = 3.0   # Minimum +% jump across a sleep/off gap to infer sleep-charging
MIN_SESSION_DURATION_S = 60.0      # Ignore ultra-brief glitches unless capacity changed
MIN_SESSION_DELTA_PCT = 1.0


def _phase_of(status: str) -> str:
    if status == "Charging":
        return "charge"
    if status == "Discharging":
        return "discharge"
    if status in ("Full", "Not charging"):
        return "plugged_idle"
    return "unknown"


def _is_sleep_gap(prev: dict[str, Any], curr: dict[str, Any]) -> tuple[bool, float]:
    """Return (is_sleep, sleep_duration_s) between two adjacent samples."""
    dt = float(curr["ts"] - prev["ts"])
    if dt <= 0:
        return False, 0.0
    recorded_sleep = float(curr.get("sleep_before_s") or 0.0)
    if recorded_sleep >= LIVE_SLEEP_MIN_S:
        return True, min(dt, recorded_sleep)
    if dt >= SLEEP_GAP_FALLBACK_S:
        return True, dt
    return False, 0.0


def _downsample_points(
    samples: list[dict[str, Any]],
    max_points: int = 120,
) -> list[dict[str, Any]]:
    """Downsample sample points while preserving endpoints and state changes."""
    n = len(samples)
    if n <= max_points:
        chosen = samples
    else:
        step = (n - 1) / (max_points - 1)
        indices = {0, n - 1}
        for i in range(1, max_points - 1):
            indices.add(int(round(i * step)))
        # Preserve status transitions and sleep boundaries
        for i in range(1, n):
            if samples[i]["status"] != samples[i - 1]["status"] or (samples[i].get("sleep_before_s") or 0) >= LIVE_SLEEP_MIN_S:
                indices.add(i - 1)
                indices.add(i)
        chosen = [samples[i] for i in sorted(indices)]

    return [
        {
            "ts": s["ts"],
            "capacity": round(float(s["capacity"]), 2),
            "power_w": round(float(s["power_w"]), 2) if s.get("power_w") is not None else None,
            "voltage_v": round(float(s["voltage_v"]), 3) if s.get("voltage_v") is not None else None,
            "status": s["status"],
            "energy_wh": round(float(s["energy_wh"]), 2) if s.get("energy_wh") is not None else None,
            "sleep_before_s": round(float(s.get("sleep_before_s") or 0.0), 1),
        }
        for s in chosen
    ]


def _estimate_full_wh(samples: list[dict[str, Any]], fallback: float | None = None) -> float | None:
    for s in reversed(samples):
        if s.get("energy_full_wh") and float(s["energy_full_wh"]) > 0:
            return float(s["energy_full_wh"])
    return fallback


def _finalize_discharge_session(
    pts: list[dict[str, Any]],
    full_wh: float | None,
    ongoing: bool,
) -> dict[str, Any] | None:
    if len(pts) < 2 and not ongoing:
        return None
    start = pts[0]
    end = pts[-1]
    total_s = float(end["ts"] - start["ts"])
    delta_pct = round(float(end["capacity"]) - float(start["capacity"]), 2)

    if not ongoing and total_s < MIN_SESSION_DURATION_S and abs(delta_pct) < MIN_SESSION_DELTA_PCT:
        return None

    active_s = 0.0
    sleep_s = 0.0
    active_drop_pct = 0.0
    sleep_drop_pct = 0.0
    weighted_power_sum = 0.0
    weighted_power_time = 0.0
    power_values: list[float] = []
    sleep_gaps: list[dict[str, Any]] = []

    for s in pts:
        pw = s.get("power_w")
        if pw is not None and float(pw) > 0.1:
            power_values.append(float(pw))

    for prev, curr in zip(pts, pts[1:]):
        dt = float(curr["ts"] - prev["ts"])
        if dt <= 0:
            continue
        is_sleep, s_dur = _is_sleep_gap(prev, curr)
        d_cap = max(0.0, float(prev["capacity"]) - float(curr["capacity"]))
        if is_sleep:
            sleep_s += s_dur
            awake_part = max(0.0, dt - s_dur)
            active_s += awake_part
            sleep_drop_pct += d_cap
            sleep_gaps.append(
                {
                    "start_ts": prev["ts"],
                    "end_ts": curr["ts"],
                    "duration_s": round(s_dur, 1),
                    "start_pct": round(float(prev["capacity"]), 1),
                    "end_pct": round(float(curr["capacity"]), 1),
                }
            )
        else:
            active_s += dt
            active_drop_pct += d_cap
            p0 = prev.get("power_w")
            p1 = curr.get("power_w")
            valid_p = [float(x) for x in (p0, p1) if x is not None and float(x) > 0.1]
            if valid_p:
                avg_seg_p = sum(valid_p) / len(valid_p)
                weighted_power_sum += avg_seg_p * dt
                weighted_power_time += dt

    eff_full_wh = _estimate_full_wh(pts, full_wh)

    # Energy used (Wh)
    if start.get("energy_wh") is not None and end.get("energy_wh") is not None:
        energy_used_wh = max(0.0, float(start["energy_wh"]) - float(end["energy_wh"]))
    elif eff_full_wh:
        energy_used_wh = max(0.0, -delta_pct) / 100.0 * eff_full_wh
    else:
        energy_used_wh = None

    active_energy_wh = (
        (active_drop_pct / 100.0) * eff_full_wh if eff_full_wh is not None else None
    )

    # Average active discharge wattage
    if weighted_power_time > 0:
        avg_power_w = weighted_power_sum / weighted_power_time
    elif active_energy_wh is not None and active_s >= 120 and active_drop_pct >= 1.0:
        avg_power_w = active_energy_wh / (active_s / 3600.0)
    elif power_values:
        avg_power_w = sum(power_values) / len(power_values)
    else:
        avg_power_w = None

    peak_power_w = max(power_values) if power_values else None
    min_power_w = min(power_values) if power_values else None

    # Active drain %/hr
    if active_s >= 300 and active_drop_pct >= 2.0:
        drain_pct_per_hr = active_drop_pct / (active_s / 3600.0)
    elif avg_power_w and eff_full_wh and eff_full_wh > 0:
        drain_pct_per_hr = (avg_power_w / eff_full_wh) * 100.0
    else:
        drain_pct_per_hr = None

    # Projected 100% -> 0% active runtime
    est_full_runtime_s = None
    if avg_power_w and avg_power_w > 0.2 and eff_full_wh:
        est_full_runtime_s = (eff_full_wh / avg_power_w) * 3600.0
    elif drain_pct_per_hr and drain_pct_per_hr > 0.1:
        est_full_runtime_s = (100.0 / drain_pct_per_hr) * 3600.0

    est_usable_runtime_s = est_full_runtime_s * 0.6 if est_full_runtime_s else None

    sleep_drain_pct_per_hr = (
        round(sleep_drop_pct / (sleep_s / 3600.0), 2) if sleep_s >= 600 else None
    )

    return {
        "id": f"d-{start['ts']}",
        "kind": "discharge",
        "ongoing": ongoing,
        "start_ts": start["ts"],
        "end_ts": end["ts"],
        "start_pct": round(float(start["capacity"]), 1),
        "end_pct": round(float(end["capacity"]), 1),
        "delta_pct": round(delta_pct, 1),
        "active_s": round(active_s, 1),
        "sleep_s": round(sleep_s, 1),
        "total_s": round(total_s, 1),
        "active_drop_pct": round(active_drop_pct, 1),
        "sleep_drop_pct": round(sleep_drop_pct, 1),
        "sleep_drain_pct_per_hr": sleep_drain_pct_per_hr,
        "energy_used_wh": round(energy_used_wh, 2) if energy_used_wh is not None else None,
        "avg_power_w": round(avg_power_w, 2) if avg_power_w is not None else None,
        "peak_power_w": round(peak_power_w, 2) if peak_power_w is not None else None,
        "min_power_w": round(min_power_w, 2) if min_power_w is not None else None,
        "drain_pct_per_hr": round(drain_pct_per_hr, 2) if drain_pct_per_hr is not None else None,
        "est_full_runtime_s": round(est_full_runtime_s, 0) if est_full_runtime_s is not None else None,
        "est_usable_runtime_s": round(est_usable_runtime_s, 0) if est_usable_runtime_s is not None else None,
        "sleep_gaps": sleep_gaps,
        "sample_count": len(pts),
        "points": _downsample_points(pts, max_points=120),
    }


def _finalize_charge_session(
    pts: list[dict[str, Any]],
    full_wh: float | None,
    ongoing: bool,
    charged_while_asleep: bool = False,
) -> dict[str, Any] | None:
    if len(pts) < 2 and not ongoing:
        return None
    start = pts[0]
    end = pts[-1]
    duration_s = float(end["ts"] - start["ts"])
    delta_pct = round(float(end["capacity"]) - float(start["capacity"]), 2)

    if not ongoing and not charged_while_asleep:
        if duration_s < MIN_SESSION_DURATION_S and delta_pct < MIN_SESSION_DELTA_PCT:
            return None

    eff_full_wh = _estimate_full_wh(pts, full_wh)

    if start.get("energy_wh") is not None and end.get("energy_wh") is not None:
        energy_added_wh = max(0.0, float(end["energy_wh"]) - float(start["energy_wh"]))
    elif eff_full_wh:
        energy_added_wh = max(0.0, delta_pct) / 100.0 * eff_full_wh
    else:
        energy_added_wh = None

    weighted_power_sum = 0.0
    weighted_power_time = 0.0
    power_values: list[float] = []
    active_s = 0.0

    if not charged_while_asleep:
        for s in pts:
            pw = s.get("power_w")
            if pw is not None and float(pw) > 0.2:
                power_values.append(float(pw))
        for prev, curr in zip(pts, pts[1:]):
            dt = float(curr["ts"] - prev["ts"])
            if dt <= 0:
                continue
            is_sleep, _ = _is_sleep_gap(prev, curr)
            if not is_sleep:
                active_s += dt
                p0 = prev.get("power_w")
                p1 = curr.get("power_w")
                valid_p = [float(x) for x in (p0, p1) if x is not None and float(x) > 0.2]
                if valid_p:
                    weighted_power_sum += (sum(valid_p) / len(valid_p)) * dt
                    weighted_power_time += dt

    if charged_while_asleep:
        avg_power_w = None
        peak_power_w = None
        pct_per_hr = None
        min_per_10pct = None
        est_20_to_80_s = None
        # If it was a short sleep charge that didn't hit a charge cap, compute a lower-bound speed
        min_avg_power_w = None
        if energy_added_wh and duration_s > 60 and duration_s <= 7200 and float(end["capacity"]) < 79.0:
            min_avg_power_w = round(energy_added_wh / (duration_s / 3600.0), 1)
    else:
        eff_dur = active_s if active_s >= 60 else duration_s
        if weighted_power_time > 0:
            avg_power_w = weighted_power_sum / weighted_power_time
        elif energy_added_wh and eff_dur >= 60 and delta_pct >= 1.0:
            avg_power_w = energy_added_wh / (eff_dur / 3600.0)
        elif power_values:
            avg_power_w = sum(power_values) / len(power_values)
        else:
            avg_power_w = None

        peak_power_w = max(power_values) if power_values else None
        if eff_dur >= 60 and delta_pct >= 1.0:
            pct_per_hr = delta_pct / (eff_dur / 3600.0)
        elif avg_power_w and eff_full_wh and eff_full_wh > 0:
            pct_per_hr = (avg_power_w / eff_full_wh) * 100.0
        else:
            pct_per_hr = None

        min_per_10pct = (600.0 / pct_per_hr) if (pct_per_hr and pct_per_hr > 0.5) else None
        est_20_to_80_s = (60.0 / pct_per_hr) * 3600.0 if (pct_per_hr and pct_per_hr > 0.5) else None
        min_avg_power_w = None

    # Charger label / mode
    charger_counts = Counter(s["charger_label"] for s in pts if s.get("charger_label"))
    charger_label = charger_counts.most_common(1)[0][0] if charger_counts else None
    charger_max_vals = [float(s["charger_max_w"]) for s in pts if s.get("charger_max_w")]
    charger_max_w = max(charger_max_vals) if charger_max_vals else None
    mode_counts = Counter(s["charge_mode"] for s in pts if s.get("charge_mode"))
    charge_mode = mode_counts.most_common(1)[0][0] if mode_counts else None

    return {
        "id": f"c-{start['ts']}",
        "kind": "charge",
        "ongoing": ongoing,
        "charged_while_asleep": charged_while_asleep,
        "start_ts": start["ts"],
        "end_ts": end["ts"],
        "start_pct": round(float(start["capacity"]), 1),
        "end_pct": round(float(end["capacity"]), 1),
        "delta_pct": round(delta_pct, 1),
        "duration_s": round(duration_s, 1),
        "active_s": round(active_s, 1) if not charged_while_asleep else 0.0,
        "energy_added_wh": round(energy_added_wh, 2) if energy_added_wh is not None else None,
        "avg_power_w": round(avg_power_w, 2) if avg_power_w is not None else None,
        "min_avg_power_w": min_avg_power_w,
        "peak_power_w": round(peak_power_w, 2) if peak_power_w is not None else None,
        "pct_per_hr": round(pct_per_hr, 1) if pct_per_hr is not None else None,
        "min_per_10pct": round(min_per_10pct, 1) if min_per_10pct is not None else None,
        "est_20_to_80_s": round(est_20_to_80_s, 0) if est_20_to_80_s is not None else None,
        "charger_label": charger_label,
        "charger_max_w": round(charger_max_w, 1) if charger_max_w is not None else None,
        "charge_mode": charge_mode,
        "sample_count": len(pts),
        "points": _downsample_points(pts, max_points=120),
    }


def segment_sessions(
    samples: list[dict[str, Any]],
    fallback_full_wh: float | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Segment chronological samples into discharge & charge sessions plus sleep bands."""
    if not samples:
        return [], []

    full_wh = _estimate_full_wh(samples, fallback_full_wh)
    sessions: list[dict[str, Any]] = []
    sleep_bands: list[dict[str, Any]] = []

    current_phase: str | None = None
    buf: list[dict[str, Any]] = []

    def flush(ongoing: bool = False) -> None:
        nonlocal buf, current_phase
        if not buf or current_phase not in ("charge", "discharge"):
            buf = []
            current_phase = None
            return
        if current_phase == "discharge":
            sess = _finalize_discharge_session(buf, full_wh, ongoing=ongoing)
        else:
            sess = _finalize_charge_session(buf, full_wh, ongoing=ongoing, charged_while_asleep=False)
        if sess is not None:
            sessions.append(sess)
        buf = []
        current_phase = None

    for idx, sample in enumerate(samples):
        phase = _phase_of(sample["status"])
        if phase == "unknown":
            continue

        if idx > 0:
            prev = samples[idx - 1]
            is_sleep, sleep_dur = _is_sleep_gap(prev, sample)
            cap_jump = float(sample["capacity"]) - float(prev["capacity"])

            if is_sleep:
                charged_during_gap = cap_jump >= SLEEP_CHARGE_MIN_DELTA_PCT
                sleep_bands.append(
                    {
                        "start_ts": prev["ts"],
                        "end_ts": sample["ts"],
                        "duration_s": round(sleep_dur, 1),
                        "start_pct": round(float(prev["capacity"]), 1),
                        "end_pct": round(float(sample["capacity"]), 1),
                        "charged": charged_during_gap,
                    }
                )
                if charged_during_gap:
                    # Close any open discharge session BEFORE the off-screen charge
                    flush(ongoing=False)
                    asleep_charge = _finalize_charge_session(
                        [prev, sample],
                        full_wh,
                        ongoing=False,
                        charged_while_asleep=True,
                    )
                    if asleep_charge is not None:
                        sessions.append(asleep_charge)
                    if phase in ("charge", "discharge"):
                        current_phase = phase
                        buf = [sample]
                    continue

        if phase == "plugged_idle":
            # Plugged in & not actively charging (e.g., at 80% threshold or 100% Full).
            # Close active charge session cleanly; ignore brief <45s hiccup mid-discharge.
            if current_phase == "charge":
                # Include boundary point so end_pct reaches the final charged %
                buf.append(sample)
                flush(ongoing=False)
            elif current_phase == "discharge":
                # Only split discharge if plugged_idle lasts or is at the end
                next_phase = _phase_of(samples[idx + 1]["status"]) if idx + 1 < len(samples) else None
                next_dt = (samples[idx + 1]["ts"] - sample["ts"]) if idx + 1 < len(samples) else 999
                if next_phase != "discharge" or next_dt >= 60:
                    flush(ongoing=False)
            continue

        if current_phase is None:
            current_phase = phase
            buf = [sample]
        elif phase == current_phase:
            buf.append(sample)
        else:
            # Transition between charge <-> discharge
            flush(ongoing=False)
            current_phase = phase
            buf = [sample]

    # Finalize trailing session as ongoing if it ended recently (< 5 min from latest sample)
    if buf and current_phase in ("charge", "discharge"):
        last_sample_ts = samples[-1]["ts"]
        is_ongoing = (last_sample_ts - buf[-1]["ts"]) <= 300
        flush(ongoing=is_ongoing)

    # Sort newest first for presentation convenience
    sessions.sort(key=lambda s: s["start_ts"], reverse=True)
    return sessions, sleep_bands


def compute_analytics(
    samples: list[dict[str, Any]],
    current_snapshot: dict[str, Any] | None = None,
    upower_info: dict[str, Any] | None = None,
    max_timeline_points: int = 420,
) -> dict[str, Any]:
    """Compute complete dashboard payload: live summary, KPIs, habits, charge curve, sessions, timeline."""
    full_wh = None
    if current_snapshot and current_snapshot.get("energy_full_wh"):
        full_wh = float(current_snapshot["energy_full_wh"])
    else:
        full_wh = _estimate_full_wh(samples)

    sessions, sleep_bands = segment_sessions(samples, fallback_full_wh=full_wh)
    discharge_sessions = [s for s in sessions if s["kind"] == "discharge"]
    charge_sessions = [s for s in sessions if s["kind"] == "charge"]
    awake_charges = [s for s in charge_sessions if not s.get("charged_while_asleep")]
    asleep_charges = [s for s in charge_sessions if s.get("charged_while_asleep")]

    # --- Discharge KPIs ("How long I last on battery") ---
    total_active_s = sum(s["active_s"] for s in discharge_sessions)
    total_sleep_s = sum(s["sleep_s"] for s in discharge_sessions)

    # Weighted average active discharge wattage across sessions with valid power
    w_sum = 0.0
    w_time = 0.0
    for s in discharge_sessions:
        if s["avg_power_w"] and s["active_s"] >= 60:
            w_sum += s["avg_power_w"] * s["active_s"]
            w_time += s["active_s"]
    avg_discharge_w = (w_sum / w_time) if w_time > 0 else None

    # Weighted average active drain %/hr
    pct_drop_sum = sum(s["active_drop_pct"] for s in discharge_sessions if s["active_s"] >= 300)
    pct_time_sum = sum(s["active_s"] for s in discharge_sessions if s["active_s"] >= 300)
    avg_drain_pct_per_hr = (
        (pct_drop_sum / (pct_time_sum / 3600.0)) if (pct_time_sum >= 600 and pct_drop_sum >= 2.0) else None
    )

    avg_full_runtime_s = None
    if avg_discharge_w and avg_discharge_w > 0.2 and full_wh:
        avg_full_runtime_s = (full_wh / avg_discharge_w) * 3600.0
    elif avg_drain_pct_per_hr and avg_drain_pct_per_hr > 0.1:
        avg_full_runtime_s = (100.0 / avg_drain_pct_per_hr) * 3600.0

    avg_80_to_20_s = avg_full_runtime_s * 0.6 if avg_full_runtime_s else None

    meaningful_discharges = [s for s in discharge_sessions if s["active_s"] >= 600]
    avg_session_active_s = (
        sum(s["active_s"] for s in meaningful_discharges) / len(meaningful_discharges)
        if meaningful_discharges
        else (total_active_s / len(discharge_sessions) if discharge_sessions else None)
    )
    longest_session_active_s = (
        max((s["active_s"] for s in discharge_sessions), default=None)
    )

    # Sleep drain %/hr
    sleep_drop_sum = sum(s["sleep_drop_pct"] for s in discharge_sessions if s["sleep_s"] >= 600)
    sleep_time_sum = sum(s["sleep_s"] for s in discharge_sessions if s["sleep_s"] >= 600)
    avg_sleep_drain_pct_per_hr = (
        round(sleep_drop_sum / (sleep_time_sum / 3600.0), 2) if sleep_time_sum >= 1200 else None
    )

    # --- Charging Speed & Habit KPIs ("When and how fast I charge") ---
    cw_sum = 0.0
    cw_time = 0.0
    peak_charge_w = None
    cpct_sum = 0.0
    ctime_sum = 0.0

    for s in awake_charges:
        dur = s["active_s"] or s["duration_s"]
        if s["avg_power_w"] and dur >= 60:
            cw_sum += s["avg_power_w"] * dur
            cw_time += dur
        if s["peak_power_w"] is not None:
            peak_charge_w = max(peak_charge_w or 0.0, s["peak_power_w"])
        if s["delta_pct"] >= 1.0 and dur >= 60:
            cpct_sum += s["delta_pct"]
            ctime_sum += dur

    avg_charge_w = (cw_sum / cw_time) if cw_time > 0 else None
    if ctime_sum >= 60 and cpct_sum >= 1.0:
        avg_charge_pct_per_hr = cpct_sum / (ctime_sum / 3600.0)
    elif avg_charge_w and full_wh and full_wh > 0:
        avg_charge_pct_per_hr = (avg_charge_w / full_wh) * 100.0
    else:
        avg_charge_pct_per_hr = None

    avg_min_per_10pct = (600.0 / avg_charge_pct_per_hr) if (avg_charge_pct_per_hr and avg_charge_pct_per_hr > 0.5) else None
    est_20_to_80_s = (60.0 / avg_charge_pct_per_hr) * 3600.0 if (avg_charge_pct_per_hr and avg_charge_pct_per_hr > 0.5) else None

    plug_in_pcts = [s["start_pct"] for s in charge_sessions]
    unplug_pcts = [s["end_pct"] for s in charge_sessions if not s["ongoing"]]
    avg_plug_in_pct = round(sum(plug_in_pcts) / len(plug_in_pcts), 1) if plug_in_pcts else None
    avg_unplug_pct = round(sum(unplug_pcts) / len(unplug_pcts), 1) if unplug_pcts else None

    span_days = 1.0
    if len(samples) >= 2:
        span_days = max(1.0, (samples[-1]["ts"] - samples[0]["ts"]) / 86400.0)
    charges_per_day = round(len(charge_sessions) / span_days, 2) if charge_sessions else 0.0

    # 24-hour charging habit distribution (local time)
    charge_starts_by_hour = [0] * 24
    charge_minutes_by_hour = [0.0] * 24
    asleep_charges_by_hour = [0] * 24

    for s in charge_sessions:
        dt_start = _dt.datetime.fromtimestamp(s["start_ts"]).astimezone()
        charge_starts_by_hour[dt_start.hour] += 1
        if s.get("charged_while_asleep"):
            asleep_charges_by_hour[dt_start.hour] += 1
            # Spread sleep charge credit lightly across its start hour (avoid inflating 10h overnight)
            charge_minutes_by_hour[dt_start.hour] += min(60.0, s["duration_s"] / 60.0)
        else:
            # Distribute awake charging minutes across exact hours covered
            cur = s["start_ts"]
            end = s["end_ts"]
            while cur < end:
                dt_cur = _dt.datetime.fromtimestamp(cur).astimezone()
                next_hour = (dt_cur.replace(minute=0, second=0, microsecond=0) + _dt.timedelta(hours=1)).timestamp()
                step_end = min(end, int(next_hour))
                charge_minutes_by_hour[dt_cur.hour] += max(0.0, (step_end - cur) / 60.0)
                cur = step_end

    hourly_habits = [
        {
            "hour": h,
            "starts": charge_starts_by_hour[h],
            "asleep_starts": asleep_charges_by_hour[h],
            "minutes": round(charge_minutes_by_hour[h], 1),
        }
        for h in range(24)
    ]

    peak_hour_obj = max(hourly_habits, key=lambda x: (x["starts"], x["minutes"])) if charge_sessions else None
    peak_charge_hour = peak_hour_obj["hour"] if (peak_hour_obj and (peak_hour_obj["starts"] > 0 or peak_hour_obj["minutes"] > 0)) else None

    # Charging speed by 10% SoC band (shows CC/CV charging curve)
    band_sums = [0.0] * 10
    band_counts = [0] * 10
    band_peaks = [0.0] * 10
    for s in samples:
        if s["status"] == "Charging" and s.get("power_w") is not None and float(s["power_w"]) > 0.2:
            cap = min(99.9, max(0.0, float(s["capacity"])))
            band = int(cap // 10)
            pw = float(s["power_w"])
            band_sums[band] += pw
            band_counts[band] += 1
            if pw > band_peaks[band]:
                band_peaks[band] = pw

    charge_speed_by_band = [
        {
            "band": f"{b * 10}–{(b + 1) * 10}%",
            "min_pct": b * 10,
            "max_pct": (b + 1) * 10,
            "avg_w": round(band_sums[b] / band_counts[b], 2) if band_counts[b] > 0 else None,
            "peak_w": round(band_peaks[b], 2) if band_counts[b] > 0 else None,
            "samples": band_counts[b],
        }
        for b in range(10)
    ]

    # Live ETA & ongoing session info
    ongoing_session = next((s for s in sessions if s.get("ongoing")), None)
    live_eta_s = None
    live_eta_label = None
    if current_snapshot:
        st = current_snapshot.get("status")
        pw = current_snapshot.get("power_w")
        e_now = current_snapshot.get("energy_wh")
        e_full = current_snapshot.get("energy_full_wh")
        thresh = current_snapshot.get("charge_threshold_pct")
        if st == "Discharging" and pw and float(pw) > 0.3 and e_now:
            live_eta_s = round((float(e_now) / float(pw)) * 3600.0)
            live_eta_label = "until empty"
        elif st == "Charging" and pw and float(pw) > 0.3 and e_now is not None and e_full:
            target_pct = float(thresh) if thresh else (80.0 if (upower_info or {}).get("charge_threshold_enabled") == "yes" else 100.0)
            target_wh = float(e_full) * (target_pct / 100.0)
            rem_wh = max(0.0, target_wh - float(e_now))
            if rem_wh > 0:
                live_eta_s = round((rem_wh / float(pw)) * 3600.0)
                live_eta_label = f"to {int(target_pct)}%"

    timeline = _downsample_points(samples, max_points=max_timeline_points)

    return {
        "current": current_snapshot,
        "upower": upower_info or {},
        "live": {
            "eta_s": live_eta_s,
            "eta_label": live_eta_label,
            "ongoing_session_id": ongoing_session["id"] if ongoing_session else None,
            "ongoing_kind": ongoing_session["kind"] if ongoing_session else None,
            "ongoing_active_s": ongoing_session.get("active_s") if ongoing_session else None,
            "ongoing_start_pct": ongoing_session.get("start_pct") if ongoing_session else None,
            "ongoing_delta_pct": ongoing_session.get("delta_pct") if ongoing_session else None,
        },
        "kpis": {
            "battery_life": {
                "avg_full_runtime_s": round(avg_full_runtime_s) if avg_full_runtime_s else None,
                "avg_80_to_20_s": round(avg_80_to_20_s) if avg_80_to_20_s else None,
                "avg_session_active_s": round(avg_session_active_s) if avg_session_active_s else None,
                "longest_session_active_s": round(longest_session_active_s) if longest_session_active_s else None,
                "avg_discharge_w": round(avg_discharge_w, 2) if avg_discharge_w else None,
                "avg_drain_pct_per_hr": round(avg_drain_pct_per_hr, 1) if avg_drain_pct_per_hr else None,
                "avg_sleep_drain_pct_per_hr": avg_sleep_drain_pct_per_hr,
                "total_active_s": round(total_active_s),
                "total_sleep_s": round(total_sleep_s),
                "discharge_count": len(discharge_sessions),
            },
            "charging": {
                "total_charges": len(charge_sessions),
                "awake_charges": len(awake_charges),
                "asleep_charges": len(asleep_charges),
                "charges_per_day": charges_per_day,
                "avg_charge_w": round(avg_charge_w, 2) if avg_charge_w else None,
                "peak_charge_w": round(peak_charge_w, 2) if peak_charge_w else None,
                "avg_charge_pct_per_hr": round(avg_charge_pct_per_hr, 1) if avg_charge_pct_per_hr else None,
                "avg_min_per_10pct": round(avg_min_per_10pct, 1) if avg_min_per_10pct else None,
                "est_20_to_80_s": round(est_20_to_80_s) if est_20_to_80_s else None,
                "avg_plug_in_pct": avg_plug_in_pct,
                "avg_unplug_pct": avg_unplug_pct,
                "peak_charge_hour": peak_charge_hour,
            },
        },
        "hourly_habits": hourly_habits,
        "charge_speed_by_band": charge_speed_by_band,
        "sessions": sessions,
        "sleep_bands": sleep_bands,
        "timeline": timeline,
    }
