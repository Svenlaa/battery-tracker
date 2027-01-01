"""Zero-overhead Digital Wellbeing / Screen Time analytics from GNOME Shell session history."""

from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any


def default_gnome_history_path() -> Path:
    env = os.environ.get("GNOME_WELLBEING_PATH")
    if env:
        return Path(env)
    xdg_data = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg_data) if xdg_data else (Path.home() / ".local" / "share")
    return base / "gnome-shell" / "session-active-history.json"


def _local_day_key(ts: int) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def _local_day_start(ts: int) -> int:
    dt = datetime.fromtimestamp(ts)
    return int(datetime(dt.year, dt.month, dt.day).timestamp())


def parse_gnome_active_intervals(
    events: list[dict[str, Any]],
    now_ts: int | None = None,
) -> list[dict[str, int]]:
    """Convert GNOME session-active-history transitions into [start_ts, end_ts] active blocks."""
    now = int(now_ts if now_ts is not None else time.time())
    if not events:
        return []

    ordered = sorted(
        (e for e in events if isinstance(e, dict) and "wallTimeSecs" in e and "newState" in e),
        key=lambda e: int(e["wallTimeSecs"]),
    )

    intervals: list[dict[str, int]] = []
    active_start: int | None = None

    for ev in ordered:
        ts = int(ev["wallTimeSecs"])
        new_state = int(ev["newState"])
        if new_state == 1:
            if active_start is None:
                active_start = ts
        else:
            if active_start is not None and ts > active_start:
                dur = ts - active_start
                # Cap pathological clock jumps at 24h
                if dur <= 86400:
                    intervals.append({"start_ts": active_start, "end_ts": ts, "duration_s": dur})
            active_start = None

    # If currently active, close the open interval at `now` (capped at 16h for safety)
    if active_start is not None and now > active_start and (now - active_start) <= 16 * 3600:
        intervals.append(
            {
                "start_ts": active_start,
                "end_ts": now,
                "duration_s": now - active_start,
                "ongoing": 1,
            }
        )

    return intervals


def _accumulate_interval_buckets(
    start_ts: int,
    end_ts: int,
    daily_s: dict[str, int],
    hourly_s: list[int],
) -> int:
    """Split an active interval across local day & hour boundaries; return late-night seconds (23:00–06:00)."""
    late_night_s = 0
    cur = start_ts
    while cur < end_ts:
        dt = datetime.fromtimestamp(cur)
        hour_start = int(dt.replace(minute=0, second=0, microsecond=0).timestamp())
        next_hour = hour_start + 3600
        seg_end = min(end_ts, next_hour)
        seg_s = seg_end - cur
        if seg_s > 0:
            day_key = dt.strftime("%Y-%m-%d")
            daily_s[day_key] = daily_s.get(day_key, 0) + seg_s
            hourly_s[dt.hour] += seg_s
            if dt.hour >= 23 or dt.hour < 6:
                late_night_s += seg_s
        cur = seg_end
    return late_night_s


def compute_wellbeing_analytics(
    since_ts: int | None = None,
    now_ts: int | None = None,
    history_path: Path | None = None,
) -> dict[str, Any]:
    """Compute Digital Wellbeing screen time metrics from GNOME Shell's native log."""
    now = int(now_ts if now_ts is not None else time.time())
    path = history_path or default_gnome_history_path()

    if not path.is_file():
        return {
            "available": False,
            "source": "gnome-shell",
            "reason": "GNOME Shell session-active-history.json not found",
        }

    try:
        raw = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        if not isinstance(raw, list):
            raw = []
    except (OSError, ValueError):
        return {
            "available": False,
            "source": "gnome-shell",
            "reason": "Unable to read session-active-history.json",
        }

    all_intervals = parse_gnome_active_intervals(raw, now_ts=now)

    # Compute today's total regardless of range
    today_start = _local_day_start(now)
    today_s = 0
    today_sessions = 0
    for iv in all_intervals:
        if iv["end_ts"] <= today_start:
            continue
        s = max(iv["start_ts"], today_start)
        e = min(iv["end_ts"], now)
        if e > s:
            today_s += e - s
            if (e - s) >= 15:
                today_sessions += 1

    # Filter intervals into selected range
    clipped: list[dict[str, int]] = []
    for iv in all_intervals:
        if since_ts is not None and iv["end_ts"] <= since_ts:
            continue
        s = max(iv["start_ts"], since_ts) if since_ts is not None else iv["start_ts"]
        e = min(iv["end_ts"], now)
        if e > s:
            clipped.append(
                {
                    "start_ts": s,
                    "end_ts": e,
                    "duration_s": e - s,
                    "ongoing": iv.get("ongoing", 0),
                }
            )

    daily_s: dict[str, int] = {}
    hourly_s = [0] * 24
    late_night_s = 0
    total_s = 0
    meaningful_durs: list[int] = []

    for iv in clipped:
        dur = iv["duration_s"]
        total_s += dur
        if dur >= 15:
            meaningful_durs.append(dur)
        late_night_s += _accumulate_interval_buckets(iv["start_ts"], iv["end_ts"], daily_s, hourly_s)

    daily_list = [
        {"date": d, "active_s": secs, "hours": round(secs / 3600.0, 2)}
        for d, secs in sorted(daily_s.items())
    ]

    days_active = max(1, len(daily_list)) if daily_list else 0
    avg_daily_s = round(total_s / days_active) if days_active else 0
    longest_s = max(meaningful_durs) if meaningful_durs else 0
    avg_session_s = round(sum(meaningful_durs) / len(meaningful_durs)) if meaningful_durs else 0
    late_night_pct = round((late_night_s / total_s) * 100.0, 1) if total_s > 0 else 0.0

    peak_hour = max(range(24), key=lambda h: hourly_s[h]) if any(hourly_s) else None

    recent_blocks = [
        {
            "start_ts": iv["start_ts"],
            "end_ts": iv["end_ts"],
            "duration_s": iv["duration_s"],
            "ongoing": bool(iv.get("ongoing")),
        }
        for iv in reversed(clipped)
        if iv["duration_s"] >= 30
    ][:12]

    return {
        "available": True,
        "source": "gnome-shell",
        "today_s": today_s,
        "today_sessions": today_sessions,
        "total_s": total_s,
        "avg_daily_s": avg_daily_s,
        "days_active": days_active,
        "session_count": len(meaningful_durs),
        "avg_session_s": avg_session_s,
        "longest_session_s": longest_s,
        "late_night_s": late_night_s,
        "late_night_pct": late_night_pct,
        "peak_hour": peak_hour,
        "daily": daily_list[-30:],
        "by_hour": [{"hour": h, "minutes": round(hourly_s[h] / 60.0, 1)} for h in range(24)],
        "recent_blocks": recent_blocks,
    }
