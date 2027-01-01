"""Unit tests for non-root system telemetry, storage events, and longitudinal analytics."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from cadence.storage import BatteryStore
from cadence.system_analytics import compute_system_analytics
from cadence.system_info import parse_journal_boots, parse_systemd_analyze


class SystemInfoParsingTests(unittest.TestCase):
    def test_parse_systemd_analyze(self) -> None:
        raw = (
            "Startup finished in 5.542s (firmware) + 2.228s (loader) + "
            "520ms (kernel) + 2.431s (initrd) + 8.639s (userspace) = 19.363s\n"
            "graphical.target reached after 8.639s in userspace.\n"
        )
        res = parse_systemd_analyze(raw)
        self.assertIsNotNone(res)
        assert res is not None
        self.assertAlmostEqual(res["firmware"], 5.54, places=2)
        self.assertAlmostEqual(res["kernel"], 0.52, places=2)
        self.assertAlmostEqual(res["userspace"], 8.64, places=2)
        self.assertAlmostEqual(res["total"], 19.36, places=2)

    def test_parse_journal_boots(self) -> None:
        raw = (
            " -1 bc17fe40b51a4d8e93014d85559d3458 Thu 2026-12-31 04:19:55 CET Fri 2027-01-01 15:26:05 CET\n"
            "  0 059457188646453887cdc38f473f6c1a Fri 2027-01-01 15:26:33 CET Fri 2027-01-01 17:04:54 CET\n"
        )
        boots = parse_journal_boots(raw, limit=10)
        self.assertEqual(len(boots), 2)
        self.assertTrue(boots[0]["current"])
        self.assertEqual(boots[0]["boot_id"], "05945718")
        self.assertEqual(boots[1]["offset"], -1)
        self.assertGreater(boots[1]["duration_s"], 3600)


class SystemStorageAndAnalyticsTests(unittest.TestCase):
    def test_system_samples_and_change_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = BatteryStore(Path(tmp) / "test.db")
            s1 = {
                "ts": 1700000000,
                "cpu_temp_c": 44.0,
                "nvme_temp_c": 31.0,
                "wifi_temp_c": 41.0,
                "fan_rpm": 0,
                "power_profile": "balanced",
                "mem_used_mb": 6144.0,
                "mem_total_mb": 16384.0,
                "disk_used_gb": 34.0,
                "disk_total_gb": 475.0,
                "disk_pct": 7.2,
                "nvme_wear_pct": 0,
                "nvme_tbw_gb": 1180.0,
                "nvme_power_on_hours": 190,
                "load_avg_15m": 0.45,
                "uptime_s": 7200.0,
                "awake_uptime_s": 3600.0,
                "kernel_version": "7.3.10-300.fc45.x86_64",
                "bios_version": "ULCN21WW",
                "os_version": "Fedora Linux 45",
            }
            store.insert_system_sample(s1)
            ev1 = store.detect_and_record_system_changes(s1, rebooted=False)
            self.assertEqual(ev1, [])

            s2 = dict(
                s1,
                ts=1700003600,
                cpu_temp_c=52.0,
                fan_rpm=2200,
                power_profile="performance",
                disk_used_gb=36.5,
                nvme_tbw_gb=1185.0,
                kernel_version="7.3.11-300.fc45.x86_64",
                bios_version="ULCN22WW",
            )
            store.insert_system_sample(s2)
            ev2 = store.detect_and_record_system_changes(s2, rebooted=True)
            self.assertEqual(set(ev2), {"kernel", "bios", "reboot"})

            samples = store.get_system_samples()
            events = store.get_system_events()
            self.assertEqual(len(samples), 2)
            self.assertEqual(len(events), 3)

            bat_samples = [
                {"ts": 1700000000, "ac_online": 0},
                {"ts": 1700003600, "ac_online": 1},
            ]
            analytics = compute_system_analytics(
                system_samples=samples,
                current_system=s2,
                hardware={"device_model": "ThinkBook 14x"},
                events=events,
                battery_samples=bat_samples,
            )
            self.assertEqual(analytics["thermals"]["cpu_avg_c"], 48.0)
            self.assertEqual(analytics["thermals"]["cpu_on_battery_avg_c"], 44.0)
            self.assertEqual(analytics["thermals"]["cpu_on_ac_avg_c"], 52.0)
            self.assertEqual(analytics["thermals"]["fan_peak_rpm"], 2200)
            self.assertEqual(analytics["storage"]["disk_delta_gb"], 2.5)
            self.assertEqual(analytics["storage"]["tbw_delta_gb"], 5.0)
            self.assertEqual(len(analytics["power_profiles"]), 2)
            self.assertEqual(analytics["uptime"]["sleep_s"], 3600.0)


if __name__ == "__main__":
    unittest.main()
