"""Unit & integration tests for Battery Tracker."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from battery_tracker.analytics import compute_analytics, segment_sessions
from battery_tracker.collector import BatteryCollector
from battery_tracker.server import BatteryTrackerServer
from battery_tracker.storage import BatteryStore
from battery_tracker.upower_import import parse_upower_history


class TestAnalyticsAndImport(unittest.TestCase):
    def test_discharge_with_sleep_and_awake_charge(self) -> None:
        base_ts = 1798800000
        samples = [
            # Active discharge: 80% -> 70% over 1 hour (sampled every 10 min) at 6.5 W
            {"ts": base_ts, "status": "Discharging", "capacity": 80.0, "energy_wh": 52.0, "energy_full_wh": 65.0, "power_w": 6.5, "sleep_before_s": 0.0},
            {"ts": base_ts + 600, "status": "Discharging", "capacity": 78.3, "energy_wh": 50.9, "energy_full_wh": 65.0, "power_w": 6.5, "sleep_before_s": 0.0},
            {"ts": base_ts + 1200, "status": "Discharging", "capacity": 76.7, "energy_wh": 49.8, "energy_full_wh": 65.0, "power_w": 6.5, "sleep_before_s": 0.0},
            {"ts": base_ts + 1800, "status": "Discharging", "capacity": 75.0, "energy_wh": 48.75, "energy_full_wh": 65.0, "power_w": 6.5, "sleep_before_s": 0.0},
            {"ts": base_ts + 2400, "status": "Discharging", "capacity": 73.3, "energy_wh": 47.6, "energy_full_wh": 65.0, "power_w": 6.5, "sleep_before_s": 0.0},
            {"ts": base_ts + 3000, "status": "Discharging", "capacity": 71.7, "energy_wh": 46.6, "energy_full_wh": 65.0, "power_w": 6.5, "sleep_before_s": 0.0},
            {"ts": base_ts + 3600, "status": "Discharging", "capacity": 70.0, "energy_wh": 45.5, "energy_full_wh": 65.0, "power_w": 6.5, "sleep_before_s": 0.0},
            # 3-hour sleep, losing 1%
            {"ts": base_ts + 3600 + 10800, "status": "Discharging", "capacity": 69.0, "energy_wh": 44.85, "energy_full_wh": 65.0, "power_w": 6.5, "sleep_before_s": 10800.0},
            # 30 more minutes active discharge (10 min spacing): 69% -> 64%
            {"ts": base_ts + 15000, "status": "Discharging", "capacity": 67.3, "energy_wh": 43.7, "energy_full_wh": 65.0, "power_w": 6.5, "sleep_before_s": 0.0},
            {"ts": base_ts + 15600, "status": "Discharging", "capacity": 65.7, "energy_wh": 42.7, "energy_full_wh": 65.0, "power_w": 6.5, "sleep_before_s": 0.0},
            {"ts": base_ts + 16200, "status": "Discharging", "capacity": 64.0, "energy_wh": 41.6, "energy_full_wh": 65.0, "power_w": 6.5, "sleep_before_s": 0.0},
            # Awake charge: 64% -> 80% over 16 min at ~39 W
            {"ts": base_ts + 16260, "status": "Charging", "capacity": 64.0, "energy_wh": 41.6, "energy_full_wh": 65.0, "power_w": 40.0, "charger_label": "USB-C PD 65W", "sleep_before_s": 0.0},
            {"ts": base_ts + 16740, "status": "Charging", "capacity": 72.0, "energy_wh": 46.8, "energy_full_wh": 65.0, "power_w": 42.0, "charger_label": "USB-C PD 65W", "sleep_before_s": 0.0},
            {"ts": base_ts + 17220, "status": "Charging", "capacity": 80.0, "energy_wh": 52.0, "energy_full_wh": 65.0, "power_w": 36.0, "charger_label": "USB-C PD 65W", "sleep_before_s": 0.0},
            {"ts": base_ts + 17300, "status": "Not charging", "capacity": 80.0, "energy_wh": 52.0, "energy_full_wh": 65.0, "power_w": 0.0, "charger_label": "USB-C PD 65W", "sleep_before_s": 0.0},
        ]

        sessions, sleep_bands = segment_sessions(samples, fallback_full_wh=65.0)
        self.assertEqual(len(sleep_bands), 1)
        self.assertFalse(sleep_bands[0]["charged"])

        dis = [s for s in sessions if s["kind"] == "discharge"]
        chg = [s for s in sessions if s["kind"] == "charge"]
        self.assertEqual(len(dis), 1)
        self.assertEqual(len(chg), 1)

        # Discharge session separates 1.5h active from 3h sleep!
        self.assertAlmostEqual(dis[0]["active_s"], 5400.0, delta=10)
        self.assertAlmostEqual(dis[0]["sleep_s"], 10800.0, delta=10)
        self.assertAlmostEqual(dis[0]["avg_power_w"], 6.5, delta=0.1)
        # 65 Wh / 6.5 W = 10 hours projected full runtime
        self.assertAlmostEqual(dis[0]["est_full_runtime_s"], 36000.0, delta=200)

        # Charge session captures awake speed & charger label
        self.assertFalse(chg[0]["charged_while_asleep"])
        self.assertEqual(chg[0]["charger_label"], "USB-C PD 65W")
        self.assertGreater(chg[0]["avg_power_w"], 35.0)
        self.assertEqual(chg[0]["peak_power_w"], 42.0)

    def test_sleep_charge_splits_discharges(self) -> None:
        t0 = 1798800000
        samples = [
            {"ts": t0, "status": "Discharging", "capacity": 50.0, "energy_full_wh": 65.0, "power_w": 7.0, "sleep_before_s": 0.0},
            {"ts": t0 + 1800, "status": "Discharging", "capacity": 40.0, "energy_full_wh": 65.0, "power_w": 7.0, "sleep_before_s": 0.0},
            # Overnight 8-hour sleep charge from 40% -> 80%
            {"ts": t0 + 1800 + 28800, "status": "Discharging", "capacity": 80.0, "energy_full_wh": 65.0, "power_w": 6.0, "sleep_before_s": 28800.0},
            {"ts": t0 + 1800 + 28800 + 1800, "status": "Discharging", "capacity": 72.0, "energy_full_wh": 65.0, "power_w": 6.0, "sleep_before_s": 0.0},
        ]
        data = compute_analytics(samples)
        dis = [s for s in data["sessions"] if s["kind"] == "discharge"]
        chg = [s for s in data["sessions"] if s["kind"] == "charge"]
        self.assertEqual(len(dis), 2)
        self.assertEqual(len(chg), 1)
        self.assertTrue(chg[0]["charged_while_asleep"])
        self.assertIsNone(chg[0]["avg_power_w"])
        self.assertEqual(data["kpis"]["charging"]["asleep_charges"], 1)
        self.assertIsNone(data["kpis"]["charging"]["avg_charge_w"])

    def test_upower_parser_filters_reboot_zero_markers(self) -> None:
        t0 = 1798810000
        charge_raw = [
            (t0, 65.0, 2),
            (t0 + 600, 0.0, 0),    # UPower reboot marker — must be ignored!
            (t0 + 600, 63.0, 2),
            (t0 + 900, 62.0, 2),
        ]
        rate_raw = [
            (t0, 7.0, 2),
            (t0 + 600, 0.0, 0),
            (t0 + 630, 8.2, 2),
            (t0 + 900, 7.5, 2),
        ]
        volt_raw = [(t0, 7.9, 2), (t0 + 630, 7.88, 2), (t0 + 900, 7.86, 2)]
        parsed = parse_upower_history(charge_raw, rate_raw, volt_raw, energy_full_wh=65.0)
        self.assertTrue(all(p["capacity"] >= 60.0 for p in parsed))
        self.assertGreaterEqual(len(parsed), 3)

    def test_store_and_http_api(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "test.db"
            store = BatteryStore(db)
            store.insert_imported_samples(
                [
                    {"ts": 1798810000, "status": "Discharging", "capacity": 80.0, "energy_full_wh": 65.0, "power_w": 7.0, "source": "upower"},
                    {"ts": 1798810600, "status": "Discharging", "capacity": 78.0, "energy_full_wh": 65.0, "power_w": 7.2, "source": "upower"},
                ]
            )
            collector = BatteryCollector(store, interval_s=60.0, auto_import_upower=False)
            server = BatteryTrackerServer(("127.0.0.1", 0), store=store, collector=collector)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as r:
                    self.assertEqual(r.status, 200)
                    self.assertTrue(json.loads(r.read())["ok"])

                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/dashboard?range=all", timeout=3) as r:
                    self.assertEqual(r.status, 200)
                    payload = json.loads(r.read())
                    self.assertIn("kpis", payload)
                    self.assertIn("sessions", payload)
                    self.assertGreaterEqual(payload["stats"]["total_samples"], 2)

                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/export?format=csv&range=all", timeout=3) as r:
                    self.assertEqual(r.status, 200)
                    csv_text = r.read().decode("utf-8")
                    self.assertIn("ts,status,capacity", csv_text)
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
