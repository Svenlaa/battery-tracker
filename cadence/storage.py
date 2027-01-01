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

CREATE TABLE IF NOT EXISTS system_samples (
    ts INTEGER PRIMARY KEY,
    cpu_temp_c REAL,
    nvme_temp_c REAL,
    wifi_temp_c REAL,
    fan_rpm INTEGER,
    power_profile TEXT,
    mem_used_mb REAL,
    mem_total_mb REAL,
    disk_used_gb REAL,
    disk_total_gb REAL,
    disk_pct REAL,
    nvme_wear_pct INTEGER,
    nvme_tbw_gb REAL,
    nvme_power_on_hours INTEGER,
    load_avg_15m REAL,
    uptime_s REAL,
    awake_uptime_s REAL,
    kernel_version TEXT,
    bios_version TEXT,
    os_version TEXT
);

CREATE TABLE IF NOT EXISTS system_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    kind TEXT NOT NULL,
    summary TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT
);

CREATE INDEX IF NOT EXISTS idx_system_events_ts ON system_events(ts);

CREATE TABLE IF NOT EXISTS ai_file_cache (
    conversation_id TEXT PRIMARY KEY,
    mtime_ns INTEGER NOT NULL,
    file_size INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL,
    ts INTEGER NOT NULL,
    kind TEXT NOT NULL,
    model TEXT,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    tool_names TEXT NOT NULL DEFAULT '',
    tool_count INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_ai_turns_ts ON ai_turns(ts);
CREATE INDEX IF NOT EXISTS idx_ai_turns_conv ON ai_turns(conversation_id);

CREATE TABLE IF NOT EXISTS ai_quota_samples (
    ts INTEGER NOT NULL,
    group_name TEXT NOT NULL,
    window TEXT NOT NULL,
    remaining_pct REAL NOT NULL,
    reset_ts INTEGER,
    PRIMARY KEY (ts, group_name, window)
);

CREATE INDEX IF NOT EXISTS idx_ai_quota_ts ON ai_quota_samples(ts);
"""


def default_db_path() -> Path:
    env = os.environ.get("CADENCE_DB")
    if env:
        return Path(env)
    return get_default_data_dir() / "cadence.db"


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

    def insert_system_sample(self, sample: dict[str, Any]) -> None:
        """Insert or replace a longitudinal system health sample."""
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO system_samples (
                    ts, cpu_temp_c, nvme_temp_c, wifi_temp_c, fan_rpm,
                    power_profile, mem_used_mb, mem_total_mb,
                    disk_used_gb, disk_total_gb, disk_pct,
                    nvme_wear_pct, nvme_tbw_gb, nvme_power_on_hours,
                    load_avg_15m, uptime_s, awake_uptime_s,
                    kernel_version, bios_version, os_version
                ) VALUES (
                    :ts, :cpu_temp_c, :nvme_temp_c, :wifi_temp_c, :fan_rpm,
                    :power_profile, :mem_used_mb, :mem_total_mb,
                    :disk_used_gb, :disk_total_gb, :disk_pct,
                    :nvme_wear_pct, :nvme_tbw_gb, :nvme_power_on_hours,
                    :load_avg_15m, :uptime_s, :awake_uptime_s,
                    :kernel_version, :bios_version, :os_version
                )
                """,
                {
                    "ts": int(sample["ts"]),
                    "cpu_temp_c": sample.get("cpu_temp_c"),
                    "nvme_temp_c": sample.get("nvme_temp_c"),
                    "wifi_temp_c": sample.get("wifi_temp_c"),
                    "fan_rpm": sample.get("fan_rpm"),
                    "power_profile": sample.get("power_profile"),
                    "mem_used_mb": sample.get("mem_used_mb"),
                    "mem_total_mb": sample.get("mem_total_mb"),
                    "disk_used_gb": sample.get("disk_used_gb"),
                    "disk_total_gb": sample.get("disk_total_gb"),
                    "disk_pct": sample.get("disk_pct"),
                    "nvme_wear_pct": sample.get("nvme_wear_pct"),
                    "nvme_tbw_gb": sample.get("nvme_tbw_gb"),
                    "nvme_power_on_hours": sample.get("nvme_power_on_hours"),
                    "load_avg_15m": sample.get("load_avg_15m"),
                    "uptime_s": sample.get("uptime_s"),
                    "awake_uptime_s": sample.get("awake_uptime_s"),
                    "kernel_version": sample.get("kernel_version"),
                    "bios_version": sample.get("bios_version"),
                    "os_version": sample.get("os_version"),
                },
            )

    def get_system_samples(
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
        query = f"SELECT * FROM system_samples {where} ORDER BY ts ASC"
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(query, params).fetchall()
            return [dict(r) for r in rows]

    def record_system_event(
        self,
        ts: int,
        kind: str,
        summary: str,
        old_value: str | None = None,
        new_value: str | None = None,
    ) -> None:
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO system_events (ts, kind, summary, old_value, new_value)
                VALUES (?, ?, ?, ?, ?)
                """,
                (int(ts), str(kind), str(summary), old_value, new_value),
            )

    def get_system_events(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM system_events ORDER BY ts DESC, id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in rows]

    def detect_and_record_system_changes(self, sample: dict[str, Any], rebooted: bool = False) -> list[str]:
        """Compare latest system snapshot against stored metadata and log updates/reboots."""
        recorded: list[str] = []
        ts = int(sample["ts"])

        checks = [
            ("last_kernel_version", sample.get("kernel_version"), "kernel", "Kernel updated"),
            ("last_bios_version", sample.get("bios_version"), "bios", "BIOS firmware updated"),
            ("last_os_version", sample.get("os_version"), "os", "OS version updated"),
        ]
        for meta_key, cur_val, kind, label in checks:
            if not cur_val:
                continue
            prev_val = self.get_meta(meta_key)
            if prev_val and prev_val != cur_val:
                self.record_system_event(
                    ts=ts,
                    kind=kind,
                    summary=f"{label}: {prev_val} → {cur_val}",
                    old_value=prev_val,
                    new_value=cur_val,
                )
                recorded.append(kind)
            self.set_meta(meta_key, str(cur_val))

        if rebooted:
            self.record_system_event(
                ts=ts,
                kind="reboot",
                summary=f"System booted ({sample.get('kernel_version') or 'Linux'})",
                old_value=None,
                new_value=sample.get("kernel_version"),
            )
            recorded.append("reboot")

        return recorded

    def get_ai_file_cache(self) -> dict[str, tuple[int, int]]:
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT conversation_id, mtime_ns, file_size FROM ai_file_cache"
            ).fetchall()
            return {
                str(r["conversation_id"]): (int(r["mtime_ns"]), int(r["file_size"]))
                for r in rows
            }

    def replace_ai_turns_for_conversation(
        self,
        conversation_id: str,
        mtime_ns: int,
        file_size: int,
        turns: Iterable[dict[str, Any]],
    ) -> None:
        rows = [
            (
                conversation_id,
                int(t["ts"]),
                str(t["kind"]),
                t.get("model"),
                int(t.get("input_tokens") or 0),
                int(t.get("output_tokens") or 0),
                int(t.get("cache_read_tokens") or 0),
                str(t.get("tool_names") or ""),
                int(t.get("tool_count") or 0),
            )
            for t in turns
        ]
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM ai_turns WHERE conversation_id = ?", (conversation_id,))
            if rows:
                conn.executemany(
                    """
                    INSERT INTO ai_turns (
                        conversation_id, ts, kind, model,
                        input_tokens, output_tokens, cache_read_tokens,
                        tool_names, tool_count
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )
            conn.execute(
                """
                INSERT OR REPLACE INTO ai_file_cache (conversation_id, mtime_ns, file_size)
                VALUES (?, ?, ?)
                """,
                (conversation_id, int(mtime_ns), int(file_size)),
            )

    def get_ai_turns(self, since_ts: int | None = None) -> list[dict[str, Any]]:
        if since_ts is not None:
            query = "SELECT * FROM ai_turns WHERE ts >= ? ORDER BY ts ASC"
            params: tuple[Any, ...] = (int(since_ts),)
        else:
            query = "SELECT * FROM ai_turns ORDER BY ts ASC"
            params = ()
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(query, params).fetchall()
            return [dict(r) for r in rows]

    def insert_ai_quota_samples(self, ts: int, groups: list[dict[str, Any]]) -> None:
        rows = []
        for g in groups:
            gname = str(g.get("name") or "")
            for b in g.get("buckets") or []:
                pct = b.get("remaining_pct")
                win = str(b.get("window") or "")
                if pct is None or not gname or not win:
                    continue
                rows.append((int(ts), gname, win, float(pct), b.get("reset_ts")))
        if not rows:
            return
        with self._lock, closing(self._connect()) as conn, conn:
            conn.executemany(
                """
                INSERT OR REPLACE INTO ai_quota_samples (ts, group_name, window, remaining_pct, reset_ts)
                VALUES (?, ?, ?, ?, ?)
                """,
                rows,
            )

    def get_ai_quota_samples(
        self,
        group_name: str,
        window: str,
        since_ts: int | None = None,
    ) -> list[dict[str, Any]]:
        if since_ts is not None:
            query = (
                "SELECT ts, remaining_pct, reset_ts FROM ai_quota_samples "
                "WHERE group_name = ? AND window = ? AND ts >= ? ORDER BY ts ASC"
            )
            params: tuple[Any, ...] = (group_name, window, int(since_ts))
        else:
            query = (
                "SELECT ts, remaining_pct, reset_ts FROM ai_quota_samples "
                "WHERE group_name = ? AND window = ? ORDER BY ts ASC"
            )
            params = (group_name, window)
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(query, params).fetchall()
            return [dict(r) for r in rows]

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
