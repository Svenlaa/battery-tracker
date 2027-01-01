"""Background battery & AI quota collector with exact suspend detection."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from .ai_usage import fetch_agy_quota_cached
from .sensors import get_clock_pair, get_upower_summary, read_battery_snapshot
from .storage import BatteryStore
from .upower_import import import_upower_history

log = logging.getLogger("cadence.collector")


class BatteryCollector:
    """Samples Linux battery sensors in the background for `cadence serve`."""

    def __init__(
        self,
        store: BatteryStore,
        interval_s: float = 15.0,
        auto_import_upower: bool = True,
    ) -> None:
        self.store = store
        self.interval_s = max(2.0, float(interval_s))
        self.auto_import_upower = auto_import_upower

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()

        self._latest_snapshot: dict[str, Any] | None = None
        self._upower_info: dict[str, Any] = {}
        self._last_upower_info_ts: float = 0.0
        self._last_ai_quota_sample_ts: float = 0.0
        self._prev_boottime: float | None = None
        self._prev_mono: float | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        if self.auto_import_upower:
            try:
                res = import_upower_history(self.store)
                log.info("UPower history sync: %s", res)
            except Exception as exc:
                log.warning("UPower history import skipped: %s", exc)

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

    def sample_once(self) -> dict[str, Any] | None:
        snap = read_battery_snapshot()
        if snap is None:
            return None

        bt, mono = get_clock_pair()
        sleep_before_s = 0.0
        if self._prev_boottime is not None and self._prev_mono is not None:
            suspend_gap = (bt - self._prev_boottime) - (mono - self._prev_mono)
            if suspend_gap >= 15.0:
                sleep_before_s = round(suspend_gap, 1)
                log.info("Detected suspend interval of %.1fs", sleep_before_s)
        self._prev_boottime = bt
        self._prev_mono = mono

        data = snap.to_dict()
        data["sleep_before_s"] = sleep_before_s
        data["source"] = "live"

        self.store.insert_live_sample(data)
        with self._lock:
            self._latest_snapshot = data
        return data

    def _run_loop(self) -> None:
        self.get_upower_info()
        while not self._stop_event.wait(timeout=self.interval_s):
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
