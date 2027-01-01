"""Unit tests for Digital Wellbeing (GNOME session history) and Antigravity AI usage analytics."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from cadence.ai_usage import (
    compute_ai_usage_analytics,
    compute_quota_forecast,
    estimate_turn_cost_usd,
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


if __name__ == "__main__":
    unittest.main()
