"""Low-overhead, incremental-cached Antigravity AI usage analytics from local transcripts."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import time
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from .storage import BatteryStore


def default_antigravity_dir() -> Path:
    env = os.environ.get("ANTIGRAVITY_DATA_DIR")
    if env:
        return Path(env)
    return Path.home() / ".gemini" / "antigravity"


def _parse_iso_ts(raw: str | None) -> int | None:
    if not raw:
        return None
    try:
        s = raw.replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except ValueError:
        return None


def _short_workspace(raw_uris: str | None) -> str | None:
    if not raw_uris:
        return None
    # workspace_uris may be JSON array, newline-separated, or comma-separated file:// URIs
    cleaned = raw_uris.strip()
    candidates: list[str] = []
    if cleaned.startswith("["):
        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, list):
                candidates = [str(x) for x in parsed if x]
        except ValueError:
            pass
    if not candidates:
        candidates = [p.strip().strip('"').strip("'") for p in cleaned.replace("\n", ",").split(",") if p.strip()]
    for uri in candidates:
        path = unquote(uri.replace("file://", "")).rstrip("/")
        if path:
            return Path(path).name or path
    return None


def read_conversation_metadata(agy_dir: Path) -> dict[str, dict[str, str | None]]:
    """Read conversation titles & workspace names from Antigravity's SQLite DB (read-only)."""
    db_path = agy_dir / "conversation_summaries.db"
    if not db_path.is_file():
        return {}
    meta: dict[str, dict[str, str | None]] = {}
    try:
        uri = f"file:{db_path}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=1.5)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT conversation_id, title, workspace_uris FROM conversation_summaries"
            ).fetchall()
            for r in rows:
                cid = str(r["conversation_id"])
                title = (r["title"] or "").strip() or None
                ws = _short_workspace(r["workspace_uris"])
                meta[cid] = {"title": title, "workspace": ws}
    except sqlite3.Error:
        return {}
    return meta


def _parse_transcript_file(conv_id: str, path: Path) -> list[dict[str, Any]]:
    """Extract lightweight turn/token records from a single Antigravity transcript.jsonl."""
    turns: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                t = d.get("type")
                ts = _parse_iso_ts(d.get("created_at"))
                if ts is None:
                    continue
                if t == "USER_INPUT":
                    turns.append(
                        {
                            "conversation_id": conv_id,
                            "ts": ts,
                            "kind": "user",
                            "model": None,
                            "input_tokens": 0,
                            "output_tokens": 0,
                            "cache_read_tokens": 0,
                            "tool_names": "",
                            "tool_count": 0,
                        }
                    )
                elif t == "PLANNER_RESPONSE":
                    tool_calls = d.get("tool_calls") or []
                    t_names = [
                        str(tc.get("name"))
                        for tc in tool_calls
                        if isinstance(tc, dict) and tc.get("name")
                    ]
                    turns.append(
                        {
                            "conversation_id": conv_id,
                            "ts": ts,
                            "kind": "model",
                            "model": d.get("model") or "unknown",
                            "input_tokens": int(d.get("input_tokens") or 0),
                            "output_tokens": int(d.get("output_tokens") or 0),
                            "cache_read_tokens": int(d.get("cache_read_tokens") or 0),
                            "tool_names": ",".join(t_names),
                            "tool_count": len(t_names),
                        }
                    )
    except OSError:
        return []
    return turns


def sync_antigravity_usage(store: BatteryStore, agy_dir: Path | None = None) -> dict[str, int]:
    """Incrementally index only new/modified Antigravity transcript.jsonl files into SQLite."""
    base = agy_dir or default_antigravity_dir()
    brain_dir = base / "brain"
    if not brain_dir.is_dir():
        return {"scanned": 0, "parsed": 0, "turns_indexed": 0}

    cached_files = store.get_ai_file_cache()
    scanned = 0
    parsed = 0
    turns_indexed = 0

    for conv_dir in brain_dir.iterdir():
        if not conv_dir.is_dir():
            continue
        transcript = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
        if not transcript.is_file():
            continue
        scanned += 1
        conv_id = conv_dir.name
        try:
            st = transcript.stat()
        except OSError:
            continue
        prev = cached_files.get(conv_id)
        if prev and prev[0] == st.st_mtime_ns and prev[1] == st.st_size:
            continue
        turns = _parse_transcript_file(conv_id, transcript)
        store.replace_ai_turns_for_conversation(conv_id, st.st_mtime_ns, st.st_size, turns)
        parsed += 1
        turns_indexed += len(turns)

    return {"scanned": scanned, "parsed": parsed, "turns_indexed": turns_indexed}


def parse_agy_usage_json(raw_output: str | None) -> dict[str, Any] | None:
    """Parse `agy usage --json` output into structured quota groups."""
    if not raw_output:
        return None
    try:
        data = json.loads(raw_output)
    except ValueError:
        return None
    cmd_data = (data.get("command") or {}).get("data") or {}
    groups_in = cmd_data.get("groups") or []
    if not groups_in:
        return None

    groups_out: list[dict[str, Any]] = []
    for g in groups_in:
        buckets_out = []
        for b in g.get("buckets") or []:
            frac = b.get("remaining_fraction")
            pct = round(float(frac) * 100.0, 1) if frac is not None else None
            reset_iso = b.get("reset_time")
            buckets_out.append(
                {
                    "id": b.get("id") or "",
                    "name": b.get("name") or "",
                    "window": b.get("window") or "",
                    "remaining_pct": pct,
                    "reset_ts": _parse_iso_ts(reset_iso) if reset_iso else None,
                    "description": b.get("description") or None,
                }
            )
        groups_out.append(
            {
                "name": g.get("name") or "",
                "description": g.get("description") or "",
                "buckets": buckets_out,
            }
        )
    return {
        "fetched_ts": int(time.time()),
        "groups": groups_out,
    }


QUOTA_CACHE_TTL_S = 180


def fetch_agy_quota_cached(
    store: BatteryStore,
    max_age_s: int = QUOTA_CACHE_TTL_S,
    force: bool = False,
) -> dict[str, Any] | None:
    """Fetch `agy usage --json` (zero LLM tokens), cached in SQLite for `max_age_s` seconds."""
    now = int(time.time())
    cached_raw = store.get_meta("agy_quota_json")
    cached_obj: dict[str, Any] | None = None
    if cached_raw:
        try:
            cached_obj = json.loads(cached_raw)
        except ValueError:
            cached_obj = None

    if not force and cached_obj and (now - int(cached_obj.get("fetched_ts") or 0)) < max_age_s:
        return cached_obj

    agy_bin = shutil.which("agy")
    if not agy_bin:
        local_agy = Path.home() / ".local" / "bin" / "agy"
        if local_agy.is_file():
            agy_bin = str(local_agy)
    if not agy_bin:
        return cached_obj

    try:
        proc = subprocess.run(
            [agy_bin, "usage", "--json"],
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            parsed = parse_agy_usage_json(proc.stdout)
            if parsed:
                store.set_meta("agy_quota_json", json.dumps(parsed, separators=(",", ":")))
                store.insert_ai_quota_samples(int(parsed["fetched_ts"]), parsed.get("groups") or [])
                return parsed
    except (OSError, subprocess.SubprocessError):
        pass

    return cached_obj


WINDOW_SECONDS = {
    "5h": 5 * 3600,
    "weekly": 7 * 86400,
}

HISTORY_LOOKBACK_SECONDS = {
    "5h": 24 * 3600,
    "weekly": 14 * 86400,
}

RECENT_BURN_WINDOW_SECONDS = {
    "5h": 5 * 3600,
    "weekly": 24 * 3600,
}

MIN_COLD_ELAPSED_SECONDS = {
    "5h": 1800,
    "weekly": 4 * 3600,
}

# Published Global Vertex AI / AI Studio per-1M-token rates: (input, cache_read, output)
MODEL_API_RATES_PER_1M: tuple[tuple[str, tuple[float, float, float]], ...] = (
    ("neon", (3.00, 0.15, 15.00)),
    ("carbon", (3.00, 0.15, 15.00)),
    ("helium", (1.50, 0.075, 7.50)),
    ("hydrogen", (1.50, 0.075, 7.50)),
    ("opus", (5.00, 0.50, 25.00)),
    ("sonnet", (3.00, 0.30, 15.00)),
)


def lookup_model_api_rates(model: str | None) -> tuple[float, float, float] | None:
    if not model:
        return None
    low = model.lower()
    for needle, rates in MODEL_API_RATES_PER_1M:
        if needle in low:
            return rates
    return None


def estimate_turn_cost_usd(
    model: str | None,
    input_tokens: int,
    cache_read_tokens: int,
    output_tokens: int,
) -> tuple[float, float, float] | None:
    """Return (input_usd, cache_usd, output_usd) at Global API rates, or None if unknown model."""
    rates = lookup_model_api_rates(model)
    if rates is None:
        return None
    r_in, r_cache, r_out = rates
    return (
        (input_tokens * r_in) / 1_000_000.0,
        (cache_read_tokens * r_cache) / 1_000_000.0,
        (output_tokens * r_out) / 1_000_000.0,
    )


def _interp_remaining(pts: list[tuple[int, float]], target_ts: int) -> float:
    """Linearly interpolate remaining_pct at target_ts within sorted pts."""
    if target_ts <= pts[0][0]:
        return pts[0][1]
    if target_ts >= pts[-1][0]:
        return pts[-1][1]
    for (t0, r0), (t1, r1) in zip(pts, pts[1:]):
        if t0 <= target_ts <= t1:
            if t1 == t0:
                return r1
            frac = (target_ts - t0) / (t1 - t0)
            return r0 + frac * (r1 - r0)
    return pts[-1][1]


def _estimate_recent_burn_rate(
    history: list[dict[str, Any]],
    window_s: int,
    reset_ts: int,
    window_start_ts: int,
    rem_pct: float,
    now: int,
    min_cold_s: int = 1800,
    lookback_s: int = RECENT_BURN_WINDOW_SECONDS["5h"],
) -> float:
    """Estimate burn rate (%/hr) over the last `lookback_s` seconds across reset boundaries."""
    cutoff = now - lookback_s
    by_reset: dict[int, dict[int, float]] = {reset_ts: {window_start_ts: 100.0, now: rem_pct}}
    untagged_prior: list[tuple[int, float]] = []

    for h in history:
        ts = int(h["ts"])
        if ts > now:
            continue
        rem = max(0.0, min(100.0, float(h["remaining_pct"])))
        h_reset = h.get("reset_ts")
        if h_reset is not None:
            seg_reset = int(h_reset)
            seg_start = seg_reset - window_s
            if seg_reset > reset_ts or ts < seg_start:
                continue
            bucket_pts = by_reset.setdefault(seg_reset, {seg_start: 100.0})
            if seg_reset == reset_ts and ts == now:
                continue
            bucket_pts[ts] = rem
        elif ts >= window_start_ts:
            if ts != now:
                by_reset[reset_ts][ts] = rem
        else:
            untagged_prior.append((ts, rem))

    segments: list[list[tuple[int, float]]] = [
        sorted(pts_map.items(), key=lambda item: item[0])
        for pts_map in by_reset.values()
    ]

    if untagged_prior:
        untagged_prior.sort(key=lambda item: item[0])
        cur_seg: list[tuple[int, float]] = []
        for ts, rem in untagged_prior:
            if cur_seg and rem > cur_seg[-1][1] + 1.0:
                segments.append(cur_seg)
                cur_seg = [(ts, rem)]
            else:
                cur_seg.append((ts, rem))
        if cur_seg:
            segments.append(cur_seg)

    total_used = 0.0
    total_elapsed_s = 0

    for pts in segments:
        if len(pts) < 2 or pts[-1][0] <= cutoff or pts[0][0] >= now:
            continue
        clipped: list[tuple[int, float]] = []
        if pts[0][0] < cutoff:
            clipped.append((cutoff, _interp_remaining(pts, cutoff)))
        for ts, rem in pts:
            if cutoff <= ts <= now and (not clipped or ts > clipped[-1][0]):
                clipped.append((ts, rem))
        if pts[-1][0] > now and (not clipped or clipped[-1][0] < now):
            clipped.append((now, _interp_remaining(pts, now)))

        for (t0, r0), (t1, r1) in zip(clipped, clipped[1:]):
            dt = t1 - t0
            if dt > 0:
                total_used += max(0.0, r0 - r1)
                total_elapsed_s += dt

    if total_elapsed_s <= 0 or total_used <= 0.0:
        return 0.0
    effective_elapsed_s = max(min_cold_s, total_elapsed_s)
    return round(total_used / (effective_elapsed_s / 3600.0), 2)


def compute_quota_forecast(
    bucket: dict[str, Any],
    history: list[dict[str, Any]],
    now_ts: int | None = None,
) -> dict[str, Any] | None:
    """Project when a quota bucket will hit 0% or what % it will end at upon reset."""
    now = int(now_ts if now_ts is not None else time.time())
    window = str(bucket.get("window") or "")
    window_s = WINDOW_SECONDS.get(window)
    rem_pct = bucket.get("remaining_pct")
    reset_ts = bucket.get("reset_ts")

    if window_s is None or rem_pct is None or not reset_ts:
        return None

    rem_pct = max(0.0, min(100.0, float(rem_pct)))
    reset_ts = int(reset_ts)
    window_start_ts = reset_ts - window_s
    if reset_ts <= now:
        return None

    time_left_s = max(0, reset_ts - now)

    # Filter recorded history to the current reset window (plus recent prior tail visible on the chart)
    tail_s = 3 * 3600 if window == "5h" else 5 * 3600
    plot_start_ts = min(window_start_ts, now - tail_s)
    prior_pts: list[dict[str, Any]] = []
    if plot_start_ts < window_start_ts:
        prior_candidates = sorted(
            (
                {"ts": int(h["ts"]), "remaining_pct": round(float(h["remaining_pct"]), 1)}
                for h in history
                if window_start_ts - window_s <= int(h["ts"]) < window_start_ts
            ),
            key=lambda p: p["ts"],
        )
        prior_pts = [p for p in prior_candidates if p["ts"] >= plot_start_ts]
        before_plot = [p for p in prior_candidates if p["ts"] < plot_start_ts]
        if before_plot and (not prior_pts or prior_pts[0]["ts"] > plot_start_ts):
            prior_pts.insert(0, before_plot[-1])

    pts = sorted(
        (
            {"ts": int(h["ts"]), "remaining_pct": round(float(h["remaining_pct"]), 1)}
            for h in history
            if window_start_ts <= int(h["ts"]) <= now
        ),
        key=lambda p: p["ts"],
    )
    if not pts or pts[-1]["ts"] < now - 30:
        pts.append({"ts": now, "remaining_pct": round(rem_pct, 1)})

    # Build plotted series: include recent prior-window points + crisp vertical reset steps
    reset_jump_pct = 5.0
    series: list[dict[str, Any]] = []

    def _append_step(pt: dict[str, Any]) -> None:
        if series:
            prev = series[-1]
            if pt["ts"] > prev["ts"] and pt["remaining_pct"] - prev["remaining_pct"] >= reset_jump_pct:
                series.append({"ts": pt["ts"], "remaining_pct": prev["remaining_pct"]})
        series.append(pt)

    if prior_pts:
        for p in prior_pts:
            _append_step(p)
        series.append({"ts": window_start_ts, "remaining_pct": prior_pts[-1]["remaining_pct"]})
    series.append({"ts": window_start_ts, "remaining_pct": 100.0})
    for p in pts:
        if p["ts"] > window_start_ts:
            _append_step(p)

    # Compute burn rate (% per hour) over a window-appropriate lookback
    # (5h for the 5h bucket, 24h for the weekly bucket) so short breaks or overnight idle don't zero it out
    burn_window_s = RECENT_BURN_WINDOW_SECONDS.get(window, 5 * 3600)
    min_cold_s = MIN_COLD_ELAPSED_SECONDS.get(window, 1800)
    burn_pct_per_hr = _estimate_recent_burn_rate(
        history,
        window_s,
        reset_ts,
        window_start_ts,
        rem_pct,
        now,
        min_cold_s=min_cold_s,
        lookback_s=burn_window_s,
    )
    if burn_pct_per_hr <= 0.01:
        projected_end_pct = round(rem_pct, 1)
        runout_ts = None
    else:
        projected_drop = burn_pct_per_hr * (time_left_s / 3600.0)
        if projected_drop >= rem_pct - 0.5:
            projected_end_pct = 0.0
            secs_to_zero = int(round((rem_pct / burn_pct_per_hr) * 3600.0))
            runout_ts = min(reset_ts, now + max(60, secs_to_zero))
        else:
            projected_end_pct = round(max(0.0, rem_pct - projected_drop), 1)
            runout_ts = None

    return {
        "window": window,
        "window_start_ts": window_start_ts,
        "now_ts": now,
        "reset_ts": reset_ts,
        "remaining_pct": round(rem_pct, 1),
        "burn_pct_per_hr": burn_pct_per_hr,
        "burn_window_s": burn_window_s,
        "projected_end_pct": projected_end_pct,
        "runout_ts": runout_ts,
        "will_run_out": runout_ts is not None,
        "points": series,
    }


def build_quota_with_forecasts(
    store: BatteryStore,
    now_ts: int | None = None,
    max_age_s: int = QUOTA_CACHE_TTL_S,
    force: bool = False,
) -> dict[str, Any] | None:
    """Fetch cached Antigravity quota and attach burn-rate forecasts for every bucket."""
    quota = fetch_agy_quota_cached(store, max_age_s=max_age_s, force=force)
    if not quota or not quota.get("groups"):
        return quota
    now = int(now_ts if now_ts is not None else time.time())
    store.insert_ai_quota_samples(int(quota.get("fetched_ts") or now), quota["groups"])
    for g in quota["groups"]:
        gname = str(g.get("name") or "")
        for b in g.get("buckets") or []:
            win = str(b.get("window") or "")
            win_s = WINDOW_SECONDS.get(win)
            lookback_s = HISTORY_LOOKBACK_SECONDS.get(win, win_s or 0)
            since_q = (
                min(int(b["reset_ts"]) - win_s, now - lookback_s)
                if win_s and b.get("reset_ts")
                else None
            )
            hist = store.get_ai_quota_samples(gname, win, since_ts=since_q) if win_s else []
            b["forecast"] = compute_quota_forecast(b, hist, now_ts=now)
    return quota


def compute_ai_usage_analytics(
    store: BatteryStore,
    since_ts: int | None = None,
    agy_dir: Path | None = None,
    sync: bool = False,
    include_quota: bool = True,
    precomputed_quota: dict[str, Any] | None = None,
    precomputed_conv_meta: dict[str, dict[str, str | None]] | None = None,
) -> dict[str, Any]:
    """Compute longitudinal Antigravity AI usage analytics from cached SQLite turns."""
    base = agy_dir or default_antigravity_dir()
    if sync:
        sync_antigravity_usage(store, agy_dir=base)

    turns = store.get_ai_turns(since_ts=since_ts)
    if not turns and not (base / "brain").is_dir():
        return {"available": False, "source": "antigravity"}

    conv_meta = precomputed_conv_meta if precomputed_conv_meta is not None else read_conversation_metadata(base)

    total_input = 0
    total_output = 0
    total_cache_read = 0
    est_in_usd = 0.0
    est_cache_usd = 0.0
    est_out_usd = 0.0
    user_prompts = 0
    model_turns = 0
    total_tool_calls = 0

    model_stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"turns": 0, "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "est_cost_usd": 0.0}
    )
    tool_counts: Counter[str] = Counter()
    daily_stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"turns": 0, "prompts": 0, "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "est_cost_usd": 0.0}
    )
    hourly_turns = [0] * 24
    conv_stats: dict[str, dict[str, Any]] = {}
    workspace_stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"conversations": 0, "turns": 0, "tokens": 0, "est_cost_usd": 0.0}
    )
    workspace_convs: dict[str, set[str]] = defaultdict(set)

    for row in turns:
        cid = row["conversation_id"]
        ts = int(row["ts"])
        dt = datetime.fromtimestamp(ts)
        day_key = dt.strftime("%Y-%m-%d")

        cm = conv_meta.get(cid, {})
        if cid not in conv_stats:
            conv_stats[cid] = {
                "id": cid,
                "title": cm.get("title") or f"Session {cid[:8]}",
                "workspace": cm.get("workspace"),
                "prompts": 0,
                "turns": 0,
                "tool_calls": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_read_tokens": 0,
                "est_cost_usd": 0.0,
                "last_ts": ts,
            }
        cs = conv_stats[cid]
        if ts > cs["last_ts"]:
            cs["last_ts"] = ts

        ws = cs["workspace"]
        if row["kind"] == "user":
            user_prompts += 1
            cs["prompts"] += 1
            daily_stats[day_key]["prompts"] += 1
        else:
            model_turns += 1
            inp = int(row["input_tokens"] or 0)
            out = int(row["output_tokens"] or 0)
            cache = int(row["cache_read_tokens"] or 0)
            tc = int(row["tool_count"] or 0)
            mdl = row["model"] or "unknown"

            total_input += inp
            total_output += out
            total_cache_read += cache
            total_tool_calls += tc

            costs = estimate_turn_cost_usd(mdl, inp, cache, out)
            turn_usd = 0.0
            if costs is not None:
                est_in_usd += costs[0]
                est_cache_usd += costs[1]
                est_out_usd += costs[2]
                turn_usd = costs[0] + costs[1] + costs[2]

            ms = model_stats[mdl]
            ms["turns"] += 1
            ms["input_tokens"] += inp
            ms["output_tokens"] += out
            ms["cache_read_tokens"] += cache
            ms["est_cost_usd"] += turn_usd

            ds = daily_stats[day_key]
            ds["turns"] += 1
            ds["input_tokens"] += inp
            ds["output_tokens"] += out
            ds["cache_read_tokens"] += cache
            ds["est_cost_usd"] += turn_usd

            hourly_turns[dt.hour] += 1

            cs["turns"] += 1
            cs["tool_calls"] += tc
            cs["input_tokens"] += inp
            cs["output_tokens"] += out
            cs["cache_read_tokens"] += cache
            cs["est_cost_usd"] += turn_usd

            if ws:
                workspace_convs[ws].add(cid)
                workspace_stats[ws]["turns"] += 1
                workspace_stats[ws]["tokens"] += inp + out + cache
                workspace_stats[ws]["est_cost_usd"] += turn_usd

            t_names = row.get("tool_names") or ""
            if t_names:
                for tn in t_names.split(","):
                    if tn:
                        tool_counts[tn] += 1

    total_tokens = total_input + total_output + total_cache_read
    cache_denom = total_input + total_cache_read
    cache_hit_pct = round((total_cache_read / cache_denom) * 100.0, 1) if cache_denom > 0 else 0.0

    models_list = []
    for mdl, ms in sorted(
        model_stats.items(),
        key=lambda kv: (kv[1]["est_cost_usd"], kv[1]["input_tokens"] + kv[1]["output_tokens"] + kv[1]["cache_read_tokens"]),
        reverse=True,
    ):
        mtok = ms["input_tokens"] + ms["output_tokens"] + ms["cache_read_tokens"]
        models_list.append(
            {
                "model": mdl,
                "turns": ms["turns"],
                "input_tokens": ms["input_tokens"],
                "output_tokens": ms["output_tokens"],
                "cache_read_tokens": ms["cache_read_tokens"],
                "total_tokens": mtok,
                "est_cost_usd": round(ms["est_cost_usd"], 2),
                "share_pct": round((mtok / total_tokens) * 100.0, 1) if total_tokens else 0.0,
            }
        )

    top_tools = [{"name": name, "count": cnt} for name, cnt in tool_counts.most_common(10)]

    workspaces_list = []
    for ws, ws_data in sorted(workspace_stats.items(), key=lambda kv: (kv[1]["est_cost_usd"], kv[1]["tokens"]), reverse=True)[:8]:
        workspaces_list.append(
            {
                "workspace": ws,
                "conversations": len(workspace_convs[ws]),
                "turns": ws_data["turns"],
                "tokens": ws_data["tokens"],
                "est_cost_usd": round(ws_data["est_cost_usd"], 2),
            }
        )

    top_conversations = sorted(
        conv_stats.values(),
        key=lambda c: (c["est_cost_usd"], c["input_tokens"] + c["output_tokens"] + c["cache_read_tokens"], c["last_ts"]),
        reverse=True,
    )[:10]
    for c in top_conversations:
        c["total_tokens"] = c["input_tokens"] + c["output_tokens"] + c["cache_read_tokens"]
        c["est_cost_usd"] = round(c["est_cost_usd"], 2)

    daily_list = [
        {
            "date": d,
            "turns": v["turns"],
            "prompts": v["prompts"],
            "input_tokens": v["input_tokens"],
            "output_tokens": v["output_tokens"],
            "cache_read_tokens": v["cache_read_tokens"],
            "total_tokens": v["input_tokens"] + v["output_tokens"] + v["cache_read_tokens"],
            "est_cost_usd": round(v["est_cost_usd"], 2),
        }
        for d, v in sorted(daily_stats.items())
    ]

    est_total_usd = round(est_in_usd + est_cache_usd + est_out_usd, 2)
    quota = (
        precomputed_quota
        if precomputed_quota is not None
        else (build_quota_with_forecasts(store) if include_quota else None)
    )

    return {
        "available": True,
        "source": "antigravity",
        "quota": quota,
        "conversations": len(conv_stats),
        "user_prompts": user_prompts,
        "model_turns": model_turns,
        "tool_calls": total_tool_calls,
        "input_tokens": total_input,
        "output_tokens": total_output,
        "cache_read_tokens": total_cache_read,
        "total_tokens": total_tokens,
        "est_cost_usd": est_total_usd,
        "est_input_cost_usd": round(est_in_usd, 2),
        "est_cache_cost_usd": round(est_cache_usd, 2),
        "est_output_cost_usd": round(est_out_usd, 2),
        "cache_hit_pct": cache_hit_pct,
        "models": models_list,
        "top_tools": top_tools,
        "workspaces": workspaces_list,
        "top_conversations": top_conversations,
        "daily": daily_list[-30:],
        "by_hour": [{"hour": h, "turns": hourly_turns[h]} for h in range(24)],
    }
