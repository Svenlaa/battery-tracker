"""Unit tests for Digital Wellbeing (GNOME session history) and Antigravity AI usage analytics."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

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

