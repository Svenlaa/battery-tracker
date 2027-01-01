"""SQLite persistence layer for battery samples, AI usage cache, and metadata."""

from __future__ import annotations

from contextlib import closing
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable

from .sensors import get_default_data_dir

SAMPLE_COLUMNS = (
    "ts",
    "status",
    "capacity",
    "energy_wh",
    "energy_full_wh",
    "energy_design_wh",
    "power_w",
    "voltage_v",
    "ac_online",
    "charger_label",
    "charger_max_w",
    "charge_mode",
    "cycle_count",
    "sleep_before_s",
    "source",
)

_SAMPLE_COLS_SQL = ", ".join(SAMPLE_COLUMNS)
_SAMPLE_PLACEHOLDERS = ", ".join("?" for _ in SAMPLE_COLUMNS)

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


def _pack_sample_row(sample: dict[str, Any], default_source: str) -> tuple[Any, ...]:
    return (
        int(sample["ts"]),
        str(sample["status"]),
        float(sample["capacity"]),
        sample.get("energy_wh"),
        sample.get("energy_full_wh"),
        sample.get("energy_design_wh"),
        sample.get("power_w"),
        sample.get("voltage_v"),
        sample.get("ac_online"),
        sample.get("charger_label"),
        sample.get("charger_max_w"),
        sample.get("charge_mode"),
        sample.get("cycle_count"),
        float(sample.get("sleep_before_s") or 0.0),
        str(sample.get("source") or default_source),
    )


class BatteryStore:
    """Thread-safe SQLite store for battery samples and AI usage cache."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path) if db_path else default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_db(self) -> None:
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.executescript(SCHEMA_SQL)

    def insert_live_sample(self, sample: dict[str, Any]) -> None:
        """Insert or replace a high-fidelity live sample."""
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                f"INSERT OR REPLACE INTO samples ({_SAMPLE_COLS_SQL}) VALUES ({_SAMPLE_PLACEHOLDERS})",
                _pack_sample_row(sample, "live"),
            )

    def insert_imported_samples(self, samples: Iterable[dict[str, Any]]) -> int:
        """Bulk insert historical UPower samples without overwriting existing live samples."""
        rows = [_pack_sample_row(s, "upower") for s in samples]
        if not rows:
            return 0
        with self._lock, closing(self._connect()) as conn, conn:
            before = conn.total_changes
            conn.executemany(
                f"INSERT OR IGNORE INTO samples ({_SAMPLE_COLS_SQL}) VALUES ({_SAMPLE_PLACEHOLDERS})",
                rows,
            )
            return conn.total_changes - before

    def get_samples(self, since_ts: int | None = None) -> list[dict[str, Any]]:
        if since_ts is not None:
            query = "SELECT * FROM samples WHERE ts >= ? ORDER BY ts ASC"
            params: tuple[Any, ...] = (int(since_ts),)
        else:
            query = "SELECT * FROM samples ORDER BY ts ASC"
            params = ()
        with self._lock, closing(self._connect()) as conn:
            return [dict(r) for r in conn.execute(query, params).fetchall()]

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
            return [dict(r) for r in conn.execute(query, params).fetchall()]

    def insert_ai_quota_samples(self, ts: int, groups: list[dict[str, Any]]) -> None:
        rows = [
            (int(ts), str(g.get("name") or ""), str(b.get("window") or ""), float(b["remaining_pct"]), b.get("reset_ts"))
            for g in groups
            for b in (g.get("buckets") or [])
            if b.get("remaining_pct") is not None and g.get("name") and b.get("window")
        ]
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
            return [dict(r) for r in conn.execute(query, params).fetchall()]

    def get_stats(self) -> dict[str, Any]:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT COUNT(*) AS total_samples FROM samples").fetchone()
            return {"total_samples": int(row["total_samples"] or 0)}
