"""SQLite persistence layer for battery samples and metadata."""

from __future__ import annotations

from contextlib import closing
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable

from .sensors import get_default_data_dir


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS samples (
    ts INTEGER PRIMARY KEY,
    status TEXT NOT NULL,
    capacity REAL NOT NULL,
    energy_wh REAL,
    energy_full_wh REAL,
    energy_design_wh REAL,
    power_w REAL,
    voltage_v REAL,
    ac_online INTEGER,
    charger_label TEXT,
    charger_max_w REAL,
    charge_mode TEXT,
    cycle_count INTEGER,
    sleep_before_s REAL NOT NULL DEFAULT 0.0,
    source TEXT NOT NULL DEFAULT 'live'
);

CREATE INDEX IF NOT EXISTS idx_samples_source_ts ON samples(source, ts);

CREATE TABLE IF NOT EXISTS metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def default_db_path() -> Path:
    env = os.environ.get("BATTERY_TRACKER_DB")
    if env:
        return Path(env)
    return get_default_data_dir() / "battery.db"


class BatteryStore:
    """Thread-safe SQLite store for battery telemetry samples."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path) if db_path else default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_db(self) -> None:
        with self._lock, closing(self._connect()) as conn, conn:
            conn.executescript(SCHEMA_SQL)

    def insert_live_sample(self, sample: dict[str, Any]) -> None:
        """Insert or replace a high-fidelity live sample."""
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO samples (
                    ts, status, capacity, energy_wh, energy_full_wh, energy_design_wh,
                    power_w, voltage_v, ac_online, charger_label, charger_max_w,
                    charge_mode, cycle_count, sleep_before_s, source
                ) VALUES (
                    :ts, :status, :capacity, :energy_wh, :energy_full_wh, :energy_design_wh,
                    :power_w, :voltage_v, :ac_online, :charger_label, :charger_max_w,
                    :charge_mode, :cycle_count, :sleep_before_s, :source
                )
                """,
                {
                    "ts": int(sample["ts"]),
                    "status": str(sample["status"]),
                    "capacity": float(sample["capacity"]),
                    "energy_wh": sample.get("energy_wh"),
                    "energy_full_wh": sample.get("energy_full_wh"),
                    "energy_design_wh": sample.get("energy_design_wh"),
                    "power_w": sample.get("power_w"),
                    "voltage_v": sample.get("voltage_v"),
                    "ac_online": sample.get("ac_online"),
                    "charger_label": sample.get("charger_label"),
                    "charger_max_w": sample.get("charger_max_w"),
                    "charge_mode": sample.get("charge_mode"),
                    "cycle_count": sample.get("cycle_count"),
                    "sleep_before_s": float(sample.get("sleep_before_s") or 0.0),
                    "source": str(sample.get("source") or "live"),
                },
            )

    def insert_imported_samples(self, samples: Iterable[dict[str, Any]]) -> int:
        """Bulk insert historical UPower samples without overwriting existing live samples."""
        rows = []
        for s in samples:
            rows.append(
                (
                    int(s["ts"]),
                    str(s["status"]),
                    float(s["capacity"]),
                    s.get("energy_wh"),
                    s.get("energy_full_wh"),
                    s.get("energy_design_wh"),
                    s.get("power_w"),
                    s.get("voltage_v"),
                    s.get("ac_online"),
                    s.get("charger_label"),
                    s.get("charger_max_w"),
                    s.get("charge_mode"),
                    s.get("cycle_count"),
                    float(s.get("sleep_before_s") or 0.0),
                    str(s.get("source") or "upower"),
                )
            )
        if not rows:
            return 0
        with self._lock, closing(self._connect()) as conn, conn:
            before = conn.total_changes
            conn.executemany(
                """
                INSERT OR IGNORE INTO samples (
                    ts, status, capacity, energy_wh, energy_full_wh, energy_design_wh,
                    power_w, voltage_v, ac_online, charger_label, charger_max_w,
                    charge_mode, cycle_count, sleep_before_s, source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            return conn.total_changes - before

    def get_samples(
        self,
        since_ts: int | None = None,
        until_ts: int | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if since_ts is not None:
            clauses.append("ts >= ?")
            params.append(int(since_ts))
        if until_ts is not None:
            clauses.append("ts <= ?")
            params.append(int(until_ts))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        query = f"SELECT * FROM samples {where} ORDER BY ts ASC"
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(query, params).fetchall()
            return [dict(r) for r in rows]

    def get_latest_sample(self) -> dict[str, Any] | None:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM samples ORDER BY ts DESC LIMIT 1").fetchone()
            return dict(row) if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?)",
                (key, value),
            )

    def get_meta(self, key: str) -> str | None:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT value FROM metadata WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else None

    def get_stats(self) -> dict[str, Any]:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_samples,
                    SUM(CASE WHEN source = 'live' THEN 1 ELSE 0 END) AS live_samples,
                    SUM(CASE WHEN source = 'upower' THEN 1 ELSE 0 END) AS upower_samples,
                    MIN(ts) AS earliest_ts,
                    MAX(ts) AS latest_ts
                FROM samples
                """
            ).fetchone()
            size_bytes = self.db_path.stat().st_size if self.db_path.exists() else 0
            return {
                "db_path": str(self.db_path),
                "size_bytes": size_bytes,
                "total_samples": int(row["total_samples"] or 0),
                "live_samples": int(row["live_samples"] or 0),
                "upower_samples": int(row["upower_samples"] or 0),
                "earliest_ts": row["earliest_ts"],
                "latest_ts": row["latest_ts"],
            }
