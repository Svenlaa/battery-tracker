"""Unit tests for Digital Wellbeing (GNOME session history) and Antigravity AI usage analytics."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from cadence.ai_usage import (
    QUOTA_CACHE_TTL_S,
    compute_ai_usage_analytics,
    compute_quota_forecast,
    estimate_turn_cost_usd,
    fetch_agy_quota_cached,
    parse_agy_usage_json,
    sync_antigravity_usage,
)
from cadence.storage import BatteryStore
from cadence.wellbeing import compute_wellbeing_analytics


class WellbeingTests(unittest.TestCase):
    def test_gnome_session_history_metrics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hist = Path(tmp) / "session-active-history.json"
            # Two active blocks: 1h daytime + 30m ongoing
            t0 = 1798800000
            events = [
                {"oldState": 0, "newState": 1, "wallTimeSecs": t0},
                {"oldState": 1, "newState": 0, "wallTimeSecs": t0 + 3600},
                {"oldState": 0, "newState": 1, "wallTimeSecs": t0 + 7200},
            ]
            hist.write_text(json.dumps(events), encoding="utf-8")

            res = compute_wellbeing_analytics(
                since_ts=t0 - 60,
                now_ts=t0 + 7200 + 1800,
                history_path=hist,
            )
            self.assertTrue(res["available"])
            self.assertEqual(res["total_s"], 5400)
            self.assertEqual(res["session_count"], 2)
            self.assertEqual(res["longest_session_s"], 3600)
            self.assertEqual(len(res["recent_blocks"]), 2)
            self.assertTrue(res["recent_blocks"][0]["ongoing"])

    def test_late_night_window_2300_to_0600(self) -> None:
        def ts(day: int, hour: int, minute: int = 0) -> int:
            return int(datetime(2027, 1, day, hour, minute).timestamp())

        with tempfile.TemporaryDirectory() as tmp:
            hist = Path(tmp) / "session-active-history.json"
            events = [
                # 22:30–23:10 (10m late night: 23:00–23:10)
                {"oldState": 0, "newState": 1, "wallTimeSecs": ts(1, 22, 30)},
                {"oldState": 1, "newState": 0, "wallTimeSecs": ts(1, 23, 10)},
                # 05:30–06:30 (30m late night: 05:30–06:00)
                {"oldState": 0, "newState": 1, "wallTimeSecs": ts(2, 5, 30)},
                {"oldState": 1, "newState": 0, "wallTimeSecs": ts(2, 6, 30)},
            ]
            hist.write_text(json.dumps(events), encoding="utf-8")

            res = compute_wellbeing_analytics(
                since_ts=ts(1, 22, 0),
                now_ts=ts(2, 7, 0),
                history_path=hist,
            )
            self.assertTrue(res["available"])
            self.assertEqual(res["total_s"], (40 + 60) * 60)
            self.assertEqual(res["late_night_s"], (10 + 30) * 60)


class AntigravityAIUsageTests(unittest.TestCase):
    def test_incremental_sync_and_analytics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            store = BatteryStore(tmp_path / "test.db")
            agy_dir = tmp_path / "agy"
            log_dir = agy_dir / "brain" / "conv-abc-123" / ".system_generated" / "logs"
            log_dir.mkdir(parents=True)

            lines = [
                json.dumps({"type": "USER_INPUT", "created_at": "2027-01-01T15:00:00Z", "content": "hi"}),
                json.dumps({
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2027-01-01T15:00:05Z",
                    "model": "gemini-4-neon-medium",
                    "input_tokens": 2000,
                    "output_tokens": 300,
                    "cache_read_tokens": 8000,
                    "tool_calls": [{"name": "read_file", "args": {}}, {"name": "edit_file", "args": {}}],
                }),
            ]
            (log_dir / "transcript.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

            # First sync parses 1 file
            s1 = sync_antigravity_usage(store, agy_dir=agy_dir)
            self.assertEqual(s1["scanned"], 1)
            self.assertEqual(s1["parsed"], 1)
            self.assertEqual(s1["turns_indexed"], 2)

            # Second sync skips unchanged file (0 parsed!)
            s2 = sync_antigravity_usage(store, agy_dir=agy_dir)
            self.assertEqual(s2["scanned"], 1)
            self.assertEqual(s2["parsed"], 0)

            res = compute_ai_usage_analytics(store, agy_dir=agy_dir, sync=False, include_quota=False)
            self.assertTrue(res["available"])
            self.assertEqual(res["conversations"], 1)
            self.assertEqual(res["user_prompts"], 1)
            self.assertEqual(res["model_turns"], 1)
            self.assertEqual(res["tool_calls"], 2)
            self.assertEqual(res["total_tokens"], 10300)
            self.assertAlmostEqual(res["cache_hit_pct"], 80.0, places=1)
            self.assertEqual(res["models"][0]["model"], "gemini-4-neon-medium")
            # Neon: 2000*3 + 8000*0.15 + 300*15 = 6000 + 1200 + 4500 = 11700 / 1e6 = $0.0117 -> $0.01
            self.assertAlmostEqual(res["est_cost_usd"], 0.01, places=2)

    def test_estimate_turn_cost_usd(self) -> None:
        neon = estimate_turn_cost_usd("gemini-4-neon-high", 1_000_000, 1_000_000, 1_000_000)
        self.assertEqual(neon, (3.00, 0.15, 15.00))
        helium = estimate_turn_cost_usd("gemini-helium-high", 1_000_000, 1_000_000, 1_000_000)
        self.assertEqual(helium, (1.50, 0.075, 7.50))
        self.assertIsNone(estimate_turn_cost_usd("unknown-model", 1000, 0, 1000))

    def test_parse_agy_usage_json(self) -> None:
        raw = json.dumps({
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {"id": "gemini-weekly", "name": "Weekly Limit Remaining", "window": "weekly", "remaining_fraction": 0.89, "reset_time": "2027-01-07T21:07:43Z"},
                                {"id": "gemini-5h", "name": "Five Hour Limit Remaining", "window": "5h", "remaining_fraction": 0.66, "reset_time": "2027-01-01T18:11:05Z"},
                            ],
                        }
                    ]
                },
            },
        })
        parsed = parse_agy_usage_json(raw)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["groups"][0]["name"], "Gemini Models")
        self.assertEqual(parsed["groups"][0]["buckets"][0]["remaining_pct"], 89.0)
        self.assertEqual(parsed["groups"][0]["buckets"][1]["remaining_pct"], 66.0)
        self.assertIsNotNone(parsed["groups"][0]["buckets"][0]["reset_ts"])

    def test_quota_forecast_runout_and_headroom(self) -> None:
        now = 1798820000
        # 5h window: 2h elapsed, 3h left, 40% remaining (used 60% in 2h = 30%/hr -> runs out in 1.33h)
        fast_bucket = {
            "window": "5h",
            "remaining_pct": 40.0,
            "reset_ts": now + 3 * 3600,
        }
        fc_fast = compute_quota_forecast(fast_bucket, [], now_ts=now)
        self.assertIsNotNone(fc_fast)
        assert fc_fast is not None
        self.assertTrue(fc_fast["will_run_out"])
        self.assertEqual(fc_fast["projected_end_pct"], 0.0)
        self.assertIsNotNone(fc_fast["runout_ts"])
        self.assertLess(fc_fast["runout_ts"], fast_bucket["reset_ts"])

        # 5h window: 2h elapsed, 3h left, 80% remaining (used 20% in 2h = 10%/hr -> ends at ~50%)
        calm_bucket = {
            "window": "5h",
            "remaining_pct": 80.0,
            "reset_ts": now + 3 * 3600,
        }
        fc_calm = compute_quota_forecast(calm_bucket, [], now_ts=now)
        self.assertIsNotNone(fc_calm)
        assert fc_calm is not None
        self.assertFalse(fc_calm["will_run_out"])
        self.assertIsNone(fc_calm["runout_ts"])
        self.assertAlmostEqual(fc_calm["projected_end_pct"], 50.0, places=0)

    def test_quota_forecast_blends_prior_history_after_reset(self) -> None:
        # Just reset 4 minutes ago, 1.4% used (raw pace would be ~21%/hr -> false runout)
        window_start = 1798827065
        now = window_start + 243
        reset_ts = window_start + 5 * 3600
        prev_reset_ts = window_start

        bucket = {
            "window": "5h",
            "remaining_pct": 98.6,
            "reset_ts": reset_ts,
        }
        # Prior 5h window used 51.8% over 4.56h (~11.35%/hr)
        prior_history = [
            {"ts": prev_reset_ts - 7000, "remaining_pct": 66.4, "reset_ts": prev_reset_ts},
            {"ts": prev_reset_ts - 1575, "remaining_pct": 48.2, "reset_ts": prev_reset_ts},
            {"ts": now, "remaining_pct": 98.6, "reset_ts": reset_ts},
        ]

        fc = compute_quota_forecast(bucket, prior_history, now_ts=now)
        self.assertIsNotNone(fc)
        assert fc is not None
        self.assertFalse(fc["will_run_out"])
        self.assertGreater(fc["burn_pct_per_hr"], 10.0)
        self.assertLess(fc["burn_pct_per_hr"], 14.0)
        self.assertGreater(fc["projected_end_pct"], 30.0)
        # Plotted points include prior-window tail before reset jump
        self.assertTrue(any(p["ts"] < window_start for p in fc["points"]))

        # Cold start (no prior history) should also damp the 4-minute spike
        fc_cold = compute_quota_forecast(bucket, [], now_ts=now)
        self.assertIsNotNone(fc_cold)
        assert fc_cold is not None
        self.assertFalse(fc_cold["will_run_out"])
        self.assertLess(fc_cold["burn_pct_per_hr"], 5.0)

    def test_quota_forecast_survives_run_and_overnight_idle(self) -> None:
        now = 1798830000
        reset_5h = now + 2 * 3600  # 3h elapsed, 2h remaining in 5h window

        # Heavy 66% burn in first 1.5h, then idle for 1.5h (e.g. a run) -> 5h lookback still sees 22%/hr -> runs out
        after_run_bucket = {"window": "5h", "remaining_pct": 34.0, "reset_ts": reset_5h}
        after_run_history = [
            {"ts": now - 9000, "remaining_pct": 67.0, "reset_ts": reset_5h},
            {"ts": now - 5400, "remaining_pct": 34.0, "reset_ts": reset_5h},
            {"ts": now - 1800, "remaining_pct": 34.0, "reset_ts": reset_5h},
        ]
        fc_5h = compute_quota_forecast(after_run_bucket, after_run_history, now_ts=now)
        self.assertIsNotNone(fc_5h)
        assert fc_5h is not None
        self.assertEqual(fc_5h["burn_window_s"], 5 * 3600)
        self.assertAlmostEqual(fc_5h["burn_pct_per_hr"], 22.0, places=1)
        self.assertTrue(fc_5h["will_run_out"])
        self.assertEqual(fc_5h["projected_end_pct"], 0.0)
        self.assertIsNotNone(fc_5h["runout_ts"])
        self.assertLess(fc_5h["runout_ts"], reset_5h)

        # Weekly bucket: 3 days elapsed, 4 days left, 50% remaining.
        # Burned 24% during daytime, then idle 10h overnight -> 24h lookback still sees 24%/day -> runs out before reset
        reset_wk = now + 4 * 86400
        overnight_wk_bucket = {"window": "weekly", "remaining_pct": 50.0, "reset_ts": reset_wk}
        overnight_wk_history = [
            {"ts": now - 30 * 3600, "remaining_pct": 74.0, "reset_ts": reset_wk},
            {"ts": now - 24 * 3600, "remaining_pct": 74.0, "reset_ts": reset_wk},
            {"ts": now - 10 * 3600, "remaining_pct": 50.0, "reset_ts": reset_wk},
            {"ts": now - 2 * 3600, "remaining_pct": 50.0, "reset_ts": reset_wk},
        ]
        fc_wk = compute_quota_forecast(overnight_wk_bucket, overnight_wk_history, now_ts=now)
        self.assertIsNotNone(fc_wk)
        assert fc_wk is not None
        self.assertEqual(fc_wk["burn_window_s"], 24 * 3600)
        self.assertAlmostEqual(fc_wk["burn_pct_per_hr"] * 24.0, 24.0, places=1)
        self.assertTrue(fc_wk["will_run_out"])
        self.assertEqual(fc_wk["projected_end_pct"], 0.0)
        self.assertIsNotNone(fc_wk["runout_ts"])
        self.assertLess(fc_wk["runout_ts"], reset_wk)

    def test_quota_forecast_preserves_surprise_reset_and_prior_anchors(self) -> None:
        now = 1798844061
        reset_wk = now + 5 * 86400 + 22 * 3600
        # Mid-window surprise reset: drained to 79.1%, then jumped to 99.5% with same reset_ts
        wk_history = [
            {"ts": now - 6 * 3600, "remaining_pct": 89.2, "reset_ts": reset_wk},
            {"ts": now - 2 * 3600, "remaining_pct": 80.5, "reset_ts": reset_wk},
            {"ts": now - 1800, "remaining_pct": 79.1, "reset_ts": reset_wk},
            {"ts": now, "remaining_pct": 99.5, "reset_ts": reset_wk},
        ]
        fc_wk = compute_quota_forecast(
            {"window": "weekly", "remaining_pct": 99.5, "reset_ts": reset_wk},
            wk_history,
            now_ts=now,
        )
        self.assertIsNotNone(fc_wk)
        assert fc_wk is not None
        self.assertGreater(fc_wk["burn_pct_per_hr"], 0.0)
        # Surprise mid-window reset inserts a vertical step at the reset sample timestamp
        self.assertEqual(fc_wk["points"][-3], {"ts": now - 1800, "remaining_pct": 79.1})
        self.assertEqual(fc_wk["points"][-2], {"ts": now, "remaining_pct": 79.1})
        self.assertEqual(fc_wk["points"][-1], {"ts": now, "remaining_pct": 99.5})

        # Just after a scheduled 5h reset: include the latest prior-window anchor before now - 3h
        window_start = now - 240
        reset_5h = window_start + 5 * 3600
        history_5h = [
            {"ts": now - 4 * 3600, "remaining_pct": 89.0, "reset_ts": window_start},
            {"ts": now - 2 * 3600, "remaining_pct": 85.0, "reset_ts": window_start},
            {"ts": now - 600, "remaining_pct": 79.8, "reset_ts": window_start},
            {"ts": now, "remaining_pct": 98.6, "reset_ts": reset_5h},
        ]
        fc_5h = compute_quota_forecast(
            {"window": "5h", "remaining_pct": 98.6, "reset_ts": reset_5h},
            history_5h,
            now_ts=now,
        )
        self.assertIsNotNone(fc_5h)
        assert fc_5h is not None
        # Anchor point at now - 4h is retained so the chart can interpolate cleanly at now - 3h
        self.assertEqual(fc_5h["points"][0]["ts"], now - 4 * 3600)
        self.assertEqual(fc_5h["points"][0]["remaining_pct"], 89.0)

    def test_fetch_agy_quota_cached_ttl_reuse_and_refresh(self) -> None:
        raw_fresh = json.dumps({
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {"id": "gemini-5h", "name": "5h", "window": "5h", "remaining_fraction": 0.68, "reset_time": "2027-01-02T04:11:05Z"},
                            ],
                        }
                    ]
                },
            },
        })
        t0 = 1798847114
        cached = {
            "fetched_ts": t0,
            "groups": [
                {
                    "name": "Gemini Models",
                    "description": "",
                    "buckets": [{"id": "gemini-5h", "name": "5h", "window": "5h", "remaining_pct": 84.3, "reset_ts": t0 + 16000}],
                }
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            store = BatteryStore(Path(tmp) / "test.db")
            store.set_meta("agy_quota_json", json.dumps(cached))

            # Within TTL (e.g. 2 min later): reuses cache without invoking `agy`
            with (
                mock.patch("cadence.ai_usage.time.time", return_value=t0 + QUOTA_CACHE_TTL_S - 60),
                mock.patch("cadence.ai_usage.shutil.which", return_value="/usr/bin/agy"),
                mock.patch("cadence.ai_usage.subprocess.run") as run_mock,
            ):
                res = fetch_agy_quota_cached(store)
                self.assertIsNotNone(res)
                assert res is not None
                self.assertEqual(res["fetched_ts"], t0)
                run_mock.assert_not_called()

            # After TTL (e.g. 10 min later, like an off-cycle update before the next timer tick): refreshes
            t_later = t0 + 600
            fake_proc = mock.Mock(returncode=0, stdout=raw_fresh)
            with (
                mock.patch("cadence.ai_usage.time.time", return_value=t_later),
                mock.patch("cadence.ai_usage.shutil.which", return_value="/usr/bin/agy"),
                mock.patch("cadence.ai_usage.subprocess.run", return_value=fake_proc) as run_mock,
            ):
                res = fetch_agy_quota_cached(store)
                self.assertIsNotNone(res)
                assert res is not None
                run_mock.assert_called_once()
                self.assertEqual(res["fetched_ts"], t_later)
                self.assertEqual(res["groups"][0]["buckets"][0]["remaining_pct"], 68.0)


if __name__ == "__main__":
    unittest.main()
