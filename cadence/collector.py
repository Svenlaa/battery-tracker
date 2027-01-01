"""Background telemetry collector with exact suspend detection and live pub/sub."""

from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Any

from .ai_usage import fetch_agy_quota_cached
from .sensors import get_clock_pair, get_upower_summary, read_battery_snapshot
from .storage import BatteryStore
from .system_info import read_hardware_info, read_system_snapshot
from .upower_import import import_upower_history

log = logging.getLogger("cadence.collector")


class BatteryCollector:
    """Samples Linux battery sensors in the background and broadcasts live events."""

    def __init__(
        self,
        store: BatteryStore,
        interval_s: float = 15.0,
        charging_interval_s: float = 5.0,
        auto_import_upower: bool = True,
    ) -> None:
        self.store = store
        self.interval_s = max(2.0, float(interval_s))
        self.charging_interval_s = max(2.0, float(charging_interval_s))
        self.auto_import_upower = auto_import_upower

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self._subscribers: set[queue.Queue[dict[str, Any]]] = set()

        self._latest_snapshot: dict[str, Any] | None = None
        self._latest_system: dict[str, Any] | None = None
        self._hardware_info: dict[str, Any] = {}
        self._last_system_sample_ts: float = 0.0
        self._last_ai_quota_sample_ts: float = 0.0
        self._last_hardware_info_ts: float = 0.0
        self._upower_info: dict[str, Any] = {}
        self._last_upower_info_ts: float = 0.0
        self._prev_boottime: float | None = None
        self._prev_mono: float | None = None
        self._last_status: str | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        if self.auto_import_upower:
            try:
                res = import_upower_history(self.store)
                log.info("UPower history sync: %s", res)
            except Exception as exc:
                log.warning("UPower history import skipped: %s", exc)

        # Take an immediate initial sample synchronously so first page load has fresh data
        self.sample_once()

        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="battery-collector",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)

    def get_latest_snapshot(self) -> dict[str, Any] | None:
        with self._lock:
            if self._latest_snapshot is not None:
                return dict(self._latest_snapshot)
        snap = read_battery_snapshot()
        return snap.to_dict() if snap else None

    def get_upower_info(self) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            if self._upower_info and (now - self._last_upower_info_ts) < 120:
                return dict(self._upower_info)
        info = get_upower_summary()
        with self._lock:
            self._upower_info = info
            self._last_upower_info_ts = now
            return dict(info)

    def get_hardware_info(self) -> dict[str, Any]:
        """Return cached static/slow-changing hardware dossier (refreshed every 10 min)."""
        now = time.time()
        with self._lock:
            if self._hardware_info and (now - self._last_hardware_info_ts) < 600:
                return dict(self._hardware_info)
        info = read_hardware_info()
        with self._lock:
            self._hardware_info = info
            self._last_hardware_info_ts = now
            return dict(info)

    def get_latest_system_snapshot(self) -> dict[str, Any] | None:
        with self._lock:
            if self._latest_system is not None:
                return dict(self._latest_system)
        hw = self.get_hardware_info()
        return read_system_snapshot(hw_info=hw)

    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=32)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def _broadcast(self, payload: dict[str, Any]) -> None:
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(payload)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(payload)
                except queue.Empty:
                    pass

    def sample_once(self) -> dict[str, Any] | None:
        snap = read_battery_snapshot()
        if snap is None:
            return None

        bt, mono = get_clock_pair()
        sleep_before_s = 0.0
        if self._prev_boottime is not None and self._prev_mono is not None:
            bt_delta = bt - self._prev_boottime
            mono_delta = mono - self._prev_mono
            suspend_gap = bt_delta - mono_delta
            if suspend_gap >= 15.0:
                sleep_before_s = round(suspend_gap, 1)
                log.info("Detected suspend interval of %.1fs", sleep_before_s)
        self._prev_boottime = bt
        self._prev_mono = mono

        data = snap.to_dict()
        data["sleep_before_s"] = sleep_before_s
        data["source"] = "live"

        self.store.insert_live_sample(data)

        status_changed = self._last_status is not None and self._last_status != snap.status
        self._last_status = snap.status

        with self._lock:
            self._latest_snapshot = data

        # Low-overhead system health sampling: at most once every 5 minutes (or on status change)
        now_m = time.monotonic()
        if status_changed or (now_m - self._last_system_sample_ts) >= 300.0:
            try:
                hw = self.get_hardware_info()
                sys_snap = read_system_snapshot(hw_info=hw)
                self.store.insert_system_sample(sys_snap)
                self.store.detect_and_record_system_changes(sys_snap, rebooted=False)
                with self._lock:
                    self._latest_system = sys_snap
                    self._last_system_sample_ts = now_m
            except Exception:
                log.debug("System health sample skipped", exc_info=True)

        self._broadcast(
            {
                "type": "sample",
                "sample": data,
                "status_changed": status_changed,
                "sleep_detected": sleep_before_s >= 60.0,
            }
        )
        return data

    def _run_loop(self) -> None:
        # Refresh upower metadata on boot
        self.get_upower_info()
        while not self._stop_event.is_set():
            wait_s = (
                self.charging_interval_s
                if self._last_status == "Charging"
                else self.interval_s
            )
            if self._stop_event.wait(timeout=wait_s):
                break
            try:
                self.sample_once()
            except Exception:
                log.exception("Failed to read/store battery sample")

            now_m = time.monotonic()
            if (now_m - self._last_ai_quota_sample_ts) >= 900.0:
                self._last_ai_quota_sample_ts = now_m
                try:
                    fetch_agy_quota_cached(self.store, max_age_s=900)
                except Exception:
                    log.debug("AI quota background sample skipped", exc_info=True)
