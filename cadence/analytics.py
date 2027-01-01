"""Battery session segmentation, runtime projection, and charging speed analytics."""

from __future__ import annotations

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


def _downsample_indices(samples: list[dict[str, Any]], max_points: int) -> list[dict[str, Any]]:
    n = len(samples)
    if n <= max_points:
        return samples
    step = (n - 1) / (max_points - 1)
    indices = {0, n - 1}
    for i in range(1, max_points - 1):
        indices.add(int(round(i * step)))
    for i in range(1, n):
        if samples[i]["status"] != samples[i - 1]["status"] or (samples[i].get("sleep_before_s") or 0) >= LIVE_SLEEP_MIN_S:
            indices.add(i - 1)
            indices.add(i)
    return [samples[i] for i in sorted(indices)]


def _downsample_session_points(samples: list[dict[str, Any]], max_points: int = 120) -> list[dict[str, Any]]:
    return [
        {
            "ts": s["ts"],
            "capacity": round(float(s["capacity"]), 2),
            "power_w": round(float(s["power_w"]), 2) if s.get("power_w") is not None else None,
        }
        for s in _downsample_indices(samples, max_points)
    ]


def _downsample_timeline_points(samples: list[dict[str, Any]], max_points: int = 420) -> list[dict[str, Any]]:
    return [
        {
            "ts": s["ts"],
            "capacity": round(float(s["capacity"]), 2),
            "status": s["status"],
            "sleep_before_s": round(float(s.get("sleep_before_s") or 0.0), 1),
        }
        for s in _downsample_indices(samples, max_points)
    ]


def _estimate_full_wh(samples: list[dict[str, Any]], fallback: float | None = None) -> float | None:
    for s in reversed(samples):
        if s.get("energy_full_wh") and float(s["energy_full_wh"]) > 0:
            return float(s["energy_full_wh"])
    return fallback


def _weighted_power(
    pts: list[dict[str, Any]],
    min_w: float,
) -> tuple[float, float, list[float]]:
    """Return (weighted_power_sum, weighted_power_time, valid_power_values) over awake intervals."""
    power_values = [float(s["power_w"]) for s in pts if s.get("power_w") is not None and float(s["power_w"]) > min_w]
    w_sum = 0.0
    w_time = 0.0
    for prev, curr in zip(pts, pts[1:]):
        dt = float(curr["ts"] - prev["ts"])
        if dt <= 0:
            continue
        is_sleep, _ = _is_sleep_gap(prev, curr)
        if is_sleep:
            continue
        valid_p = [float(x) for x in (prev.get("power_w"), curr.get("power_w")) if x is not None and float(x) > min_w]
        if valid_p:
            w_sum += (sum(valid_p) / len(valid_p)) * dt
            w_time += dt
    return w_sum, w_time, power_values


def _finalize_discharge_session(
    pts: list[dict[str, Any]],
    full_wh: float | None,
    ongoing: bool,
) -> dict[str, Any] | None:
    if len(pts) < 2 and not ongoing:
        return None
    start, end = pts[0], pts[-1]
    total_s = float(end["ts"] - start["ts"])
    delta_pct = round(float(end["capacity"]) - float(start["capacity"]), 2)

    if not ongoing and total_s < MIN_SESSION_DURATION_S and abs(delta_pct) < MIN_SESSION_DELTA_PCT:
        return None

    active_s = 0.0
    sleep_s = 0.0
    active_drop_pct = 0.0
    sleep_drop_pct = 0.0
    sleep_gaps: list[dict[str, Any]] = []

    for prev, curr in zip(pts, pts[1:]):
        dt = float(curr["ts"] - prev["ts"])
        if dt <= 0:
            continue
        is_sleep, s_dur = _is_sleep_gap(prev, curr)
        d_cap = max(0.0, float(prev["capacity"]) - float(curr["capacity"]))
        if is_sleep:
            sleep_s += s_dur
            active_s += max(0.0, dt - s_dur)
            sleep_drop_pct += d_cap
            sleep_gaps.append({"start_ts": prev["ts"], "end_ts": curr["ts"]})
        else:
            active_s += dt
            active_drop_pct += d_cap

    w_sum, w_time, power_values = _weighted_power(pts, min_w=0.1)
    eff_full_wh = _estimate_full_wh(pts, full_wh)

    if start.get("energy_wh") is not None and end.get("energy_wh") is not None:
        energy_used_wh = max(0.0, float(start["energy_wh"]) - float(end["energy_wh"]))
    elif eff_full_wh:
        energy_used_wh = max(0.0, -delta_pct) / 100.0 * eff_full_wh
    else:
        energy_used_wh = None

    active_energy_wh = (active_drop_pct / 100.0) * eff_full_wh if eff_full_wh is not None else None

    if w_time > 0:
        avg_power_w = w_sum / w_time
    elif active_energy_wh is not None and active_s >= 120 and active_drop_pct >= 1.0:
        avg_power_w = active_energy_wh / (active_s / 3600.0)
    elif power_values:
        avg_power_w = sum(power_values) / len(power_values)
    else:
        avg_power_w = None

    peak_power_w = max(power_values) if power_values else None

    if active_s >= 300 and active_drop_pct >= 2.0:
        drain_pct_per_hr = active_drop_pct / (active_s / 3600.0)
    elif avg_power_w and eff_full_wh and eff_full_wh > 0:
        drain_pct_per_hr = (avg_power_w / eff_full_wh) * 100.0
    else:
        drain_pct_per_hr = None

    est_full_runtime_s = None
    if avg_power_w and avg_power_w > 0.2 and eff_full_wh:
        est_full_runtime_s = (eff_full_wh / avg_power_w) * 3600.0
    elif drain_pct_per_hr and drain_pct_per_hr > 0.1:
        est_full_runtime_s = (100.0 / drain_pct_per_hr) * 3600.0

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
        "energy_used_wh": round(energy_used_wh, 2) if energy_used_wh is not None else None,
        "avg_power_w": round(avg_power_w, 2) if avg_power_w is not None else None,
        "peak_power_w": round(peak_power_w, 2) if peak_power_w is not None else None,
        "est_full_runtime_s": round(est_full_runtime_s, 0) if est_full_runtime_s is not None else None,
        "sleep_gaps": sleep_gaps,
        "points": _downsample_session_points(pts, max_points=120),
        "_active_drop_pct": active_drop_pct,
        "_sleep_drop_pct": sleep_drop_pct,
    }


def _finalize_charge_session(
    pts: list[dict[str, Any]],
    full_wh: float | None,
    ongoing: bool,
    charged_while_asleep: bool = False,
) -> dict[str, Any] | None:
    if len(pts) < 2 and not ongoing:
        return None
    start, end = pts[0], pts[-1]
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

    active_s = 0.0
    if charged_while_asleep:
        avg_power_w = peak_power_w = pct_per_hr = est_20_to_80_s = None
        min_avg_power_w = (
            round(energy_added_wh / (duration_s / 3600.0), 1)
            if energy_added_wh and 60 < duration_s <= 7200 and float(end["capacity"]) < 79.0
            else None
        )
    else:
        for prev, curr in zip(pts, pts[1:]):
            dt = float(curr["ts"] - prev["ts"])
            if dt > 0 and not _is_sleep_gap(prev, curr)[0]:
                active_s += dt
        w_sum, w_time, power_values = _weighted_power(pts, min_w=0.2)
        eff_dur = active_s if active_s >= 60 else duration_s
        if w_time > 0:
            avg_power_w = w_sum / w_time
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

        est_20_to_80_s = (60.0 / pct_per_hr) * 3600.0 if (pct_per_hr and pct_per_hr > 0.5) else None
        min_avg_power_w = None

    charger_counts = Counter(s["charger_label"] for s in pts if s.get("charger_label"))
    charger_label = charger_counts.most_common(1)[0][0] if charger_counts else None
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
        "est_20_to_80_s": round(est_20_to_80_s, 0) if est_20_to_80_s is not None else None,
        "charger_label": charger_label,
        "charge_mode": charge_mode,
        "points": _downsample_session_points(pts, max_points=120),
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
            is_sleep, _ = _is_sleep_gap(prev, sample)
            cap_jump = float(sample["capacity"]) - float(prev["capacity"])

            if is_sleep:
                charged_during_gap = cap_jump >= SLEEP_CHARGE_MIN_DELTA_PCT
                sleep_bands.append(
                    {
                        "start_ts": prev["ts"],
                        "end_ts": sample["ts"],
                        "charged": charged_during_gap,
                    }
                )
                if charged_during_gap:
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
            if current_phase == "charge":
                buf.append(sample)
                flush(ongoing=False)
            elif current_phase == "discharge":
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
            flush(ongoing=False)
            current_phase = phase
            buf = [sample]

    if buf and current_phase in ("charge", "discharge"):
        is_ongoing = (samples[-1]["ts"] - buf[-1]["ts"]) <= 300
        flush(ongoing=is_ongoing)

    sessions.sort(key=lambda s: s["start_ts"], reverse=True)
    return sessions, sleep_bands


def compute_analytics(
    samples: list[dict[str, Any]],
    current_snapshot: dict[str, Any] | None = None,
    upower_info: dict[str, Any] | None = None,
    max_timeline_points: int = 420,
) -> dict[str, Any]:
    """Compute battery analytics: live ETA, endurance KPIs, charging summary, sessions, and timeline."""
    full_wh = (
        float(current_snapshot["energy_full_wh"])
        if current_snapshot and current_snapshot.get("energy_full_wh")
        else _estimate_full_wh(samples)
    )

    sessions, sleep_bands = segment_sessions(samples, fallback_full_wh=full_wh)
    discharge_sessions = [s for s in sessions if s["kind"] == "discharge"]
    charge_sessions = [s for s in sessions if s["kind"] == "charge"]
    awake_charges = [s for s in charge_sessions if not s.get("charged_while_asleep")]
    asleep_charges = [s for s in charge_sessions if s.get("charged_while_asleep")]

    # --- Discharge KPIs ---
    w_sum = sum(s["avg_power_w"] * s["active_s"] for s in discharge_sessions if s["avg_power_w"] and s["active_s"] >= 60)
    w_time = sum(s["active_s"] for s in discharge_sessions if s["avg_power_w"] and s["active_s"] >= 60)
    avg_discharge_w = (w_sum / w_time) if w_time > 0 else None

    pct_drop_sum = sum(s["_active_drop_pct"] for s in discharge_sessions if s["active_s"] >= 300)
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

    total_active_s = sum(s["active_s"] for s in discharge_sessions)
    meaningful_discharges = [s for s in discharge_sessions if s["active_s"] >= 600]
    avg_session_active_s = (
        sum(s["active_s"] for s in meaningful_discharges) / len(meaningful_discharges)
        if meaningful_discharges
        else (total_active_s / len(discharge_sessions) if discharge_sessions else None)
    )
    longest_session_active_s = max((s["active_s"] for s in discharge_sessions), default=None)

    sleep_drop_sum = sum(s["_sleep_drop_pct"] for s in discharge_sessions if s["sleep_s"] >= 600)
    sleep_time_sum = sum(s["sleep_s"] for s in discharge_sessions if s["sleep_s"] >= 600)
    avg_sleep_drain_pct_per_hr = (
        round(sleep_drop_sum / (sleep_time_sum / 3600.0), 2) if sleep_time_sum >= 1200 else None
    )

    # Strip internal drop accumulators from serialized sessions
    for s in discharge_sessions:
        s.pop("_active_drop_pct", None)
        s.pop("_sleep_drop_pct", None)

    # --- Charging KPIs ---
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

    # --- Live ETA (for CLI status) ---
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
            rem_wh = max(0.0, float(e_full) * (target_pct / 100.0) - float(e_now))
            if rem_wh > 0:
                live_eta_s = round((rem_wh / float(pw)) * 3600.0)
                live_eta_label = f"to {int(target_pct)}%"

    return {
        "current": current_snapshot,
        "upower": upower_info or {},
        "live": {"eta_s": live_eta_s, "eta_label": live_eta_label},
        "kpis": {
            "battery_life": {
                "avg_full_runtime_s": round(avg_full_runtime_s) if avg_full_runtime_s else None,
                "avg_80_to_20_s": round(avg_80_to_20_s) if avg_80_to_20_s else None,
                "avg_session_active_s": round(avg_session_active_s) if avg_session_active_s else None,
                "longest_session_active_s": round(longest_session_active_s) if longest_session_active_s else None,
                "avg_discharge_w": round(avg_discharge_w, 2) if avg_discharge_w else None,
                "avg_sleep_drain_pct_per_hr": avg_sleep_drain_pct_per_hr,
            },
            "charging": {
                "total_charges": len(charge_sessions),
                "awake_charges": len(awake_charges),
                "asleep_charges": len(asleep_charges),
                "avg_charge_w": round(avg_charge_w, 2) if avg_charge_w else None,
                "peak_charge_w": round(peak_charge_w, 2) if peak_charge_w else None,
                "avg_charge_pct_per_hr": round(avg_charge_pct_per_hr, 1) if avg_charge_pct_per_hr else None,
            },
        },
        "sessions": sessions,
        "sleep_bands": sleep_bands,
        "timeline": _downsample_timeline_points(samples, max_points=max_timeline_points),
    }
