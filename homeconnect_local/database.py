"""SQLite state, history, cycle runs, and settings store for Home Connect Local Server."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


class Database:
    """Thread-safe SQLite store backing /data/homeconnect-local.db."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS appliances (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    slug TEXT UNIQUE NOT NULL,
                    name TEXT NOT NULL,
                    haid TEXT UNIQUE NOT NULL,
                    brand TEXT NOT NULL DEFAULT 'Siemens',
                    appliance_type TEXT NOT NULL DEFAULT 'Appliance',
                    model TEXT NOT NULL DEFAULT '',
                    vib TEXT NOT NULL DEFAULT '',
                    enumber TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT 'appliance',
                    host TEXT NOT NULL DEFAULT '',
                    connection_type TEXT NOT NULL DEFAULT 'AES',
                    psk64 TEXT NOT NULL DEFAULT '',
                    iv64 TEXT NOT NULL DEFAULT '',
                    features_json TEXT NOT NULL DEFAULT '{}',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    last_error TEXT,
                    last_seen REAL,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    appliance_id INTEGER NOT NULL REFERENCES appliances(id) ON DELETE CASCADE,
                    timestamp REAL NOT NULL,
                    operation_state TEXT,
                    program TEXT,
                    progress_percent REAL,
                    current_temperature REAL,
                    target_temperature REAL,
                    door_state TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_history_app_ts ON history(appliance_id, timestamp);

                CREATE TABLE IF NOT EXISTS runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    appliance_id INTEGER NOT NULL REFERENCES appliances(id) ON DELETE CASCADE,
                    program TEXT NOT NULL,
                    started_at REAL NOT NULL,
                    ended_at REAL,
                    duration_minutes INTEGER NOT NULL DEFAULT 0,
                    outcome TEXT NOT NULL DEFAULT 'completed',
                    target_temperature REAL
                );
                CREATE INDEX IF NOT EXISTS idx_runs_app_start ON runs(appliance_id, started_at);

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # --- Settings ---
    def get_setting(self, key: str, default: Optional[str] = None) -> Optional[str]:
        with self._lock:
            row = self._conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
            self._conn.commit()

    def get_all_settings(self) -> Dict[str, str]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
            return {r["key"]: r["value"] for r in rows}

    # --- Appliances ---
    def _row_to_appliance(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        try:
            d["features"] = json.loads(d.pop("features_json") or "{}")
        except Exception:
            d["features"] = {}
        d["enabled"] = bool(d.get("enabled", 1))
        return d

    def list_appliances(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM appliances ORDER BY id ASC").fetchall()
            return [self._row_to_appliance(r) for r in rows]

    def get_appliance(self, appliance_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM appliances WHERE id = ?", (appliance_id,)).fetchone()
            return self._row_to_appliance(row) if row else None

    def get_appliance_by_haid(self, haid: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM appliances WHERE haid = ?", (haid,)).fetchone()
            return self._row_to_appliance(row) if row else None

    def upsert_appliance(self, data: Dict[str, Any]) -> Dict[str, Any]:
        now = time.time()
        features_json = json.dumps(data.get("features") or {})
        haid = data["haid"].strip()
        slug = data["slug"].strip()
        with self._lock:
            existing = self._conn.execute("SELECT id FROM appliances WHERE haid = ?", (haid,)).fetchone()
            if existing:
                app_id = existing["id"]
                self._conn.execute(
                    """
                    UPDATE appliances SET
                        slug = ?, name = ?, brand = ?, appliance_type = ?, model = ?,
                        vib = ?, enumber = ?, category = ?, host = ?, connection_type = ?,
                        psk64 = ?, iv64 = ?, features_json = ?, enabled = ?
                    WHERE id = ?
                    """,
                    (
                        slug,
                        data["name"],
                        data.get("brand", "Siemens"),
                        data.get("type", "Appliance"),
                        data.get("model", ""),
                        data.get("vib", ""),
                        data.get("enumber", ""),
                        data.get("category", "appliance"),
                        data.get("host", ""),
                        data.get("connection_type", "AES"),
                        data.get("psk64", ""),
                        data.get("iv64", ""),
                        features_json,
                        1 if data.get("enabled", True) else 0,
                        app_id,
                    ),
                )
            else:
                cur = self._conn.execute(
                    """
                    INSERT INTO appliances (
                        slug, name, haid, brand, appliance_type, model, vib, enumber,
                        category, host, connection_type, psk64, iv64, features_json,
                        enabled, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        slug,
                        data["name"],
                        haid,
                        data.get("brand", "Siemens"),
                        data.get("type", "Appliance"),
                        data.get("model", ""),
                        data.get("vib", ""),
                        data.get("enumber", ""),
                        data.get("category", "appliance"),
                        data.get("host", ""),
                        data.get("connection_type", "AES"),
                        data.get("psk64", ""),
                        data.get("iv64", ""),
                        features_json,
                        1 if data.get("enabled", True) else 0,
                        now,
                    ),
                )
                app_id = cur.lastrowid
            self._conn.commit()
            return self.get_appliance(app_id)  # type: ignore[return-value]

    def update_appliance(self, appliance_id: int, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        allowed = {"name", "host", "connection_type", "psk64", "iv64", "enabled", "slug"}
        updates = []
        params: List[Any] = []
        for k, v in fields.items():
            if k in allowed and v is not None:
                updates.append(f"{k} = ?")
                params.append(1 if (k == "enabled" and v) else (0 if (k == "enabled" and not v) else v))
        if not updates:
            return self.get_appliance(appliance_id)
        params.append(appliance_id)
        with self._lock:
            self._conn.execute(f"UPDATE appliances SET {', '.join(updates)} WHERE id = ?", params)
            self._conn.commit()
            return self.get_appliance(appliance_id)

    def update_status_meta(self, appliance_id: int, *, last_error: Optional[str], last_seen: Optional[float]) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE appliances SET last_error = ?, last_seen = COALESCE(?, last_seen) WHERE id = ?",
                (last_error, last_seen, appliance_id),
            )
            self._conn.commit()

    def delete_appliance(self, appliance_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM appliances WHERE id = ?", (appliance_id,))
            self._conn.commit()
            return cur.rowcount > 0

    # --- History & Runs ---
    def add_history(
        self,
        appliance_id: int,
        *,
        operation_state: Optional[str],
        program: Optional[str],
        progress_percent: Optional[float],
        current_temperature: Optional[float],
        target_temperature: Optional[float],
        door_state: Optional[str],
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO history (
                    appliance_id, timestamp, operation_state, program,
                    progress_percent, current_temperature, target_temperature, door_state
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    appliance_id,
                    time.time(),
                    operation_state,
                    program,
                    progress_percent,
                    current_temperature,
                    target_temperature,
                    door_state,
                ),
            )
            self._conn.commit()

    def get_history(self, appliance_id: int, *, hours: int = 24, limit: int = 1000) -> List[Dict[str, Any]]:
        since = time.time() - (hours * 3600)
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM history
                WHERE appliance_id = ? AND timestamp >= ?
                ORDER BY timestamp DESC LIMIT ?
                """,
                (appliance_id, since, limit),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["timestamp"] = datetime.fromtimestamp(d["timestamp"], tz=timezone.utc).isoformat()
                out.append(d)
            return out

    def purge_old_history(self, days: int) -> int:
        if days <= 0:
            return 0
        cutoff = time.time() - (days * 86400)
        with self._lock:
            cur = self._conn.execute("DELETE FROM history WHERE timestamp < ?", (cutoff,))
            self._conn.commit()
            return cur.rowcount

    def record_run(
        self,
        appliance_id: int,
        *,
        program: str,
        started_at: float,
        ended_at: float,
        outcome: str = "completed",
        target_temperature: Optional[float] = None,
    ) -> int:
        dur_mins = max(0, round((ended_at - started_at) / 60))
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO runs (appliance_id, program, started_at, ended_at, duration_minutes, outcome, target_temperature)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (appliance_id, program or "Unknown", started_at, ended_at, dur_mins, outcome, target_temperature),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def delete_run(self, appliance_id: int, run_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM runs WHERE id = ? AND appliance_id = ?", (run_id, appliance_id))
            self._conn.commit()
            return cur.rowcount > 0

    def get_statistics(self, appliance_id: Optional[int] = None, *, days: int = 30) -> Dict[str, Any]:
        since = time.time() - (days * 86400) if days > 0 else 0
        with self._lock:
            if appliance_id is not None:
                rows = self._conn.execute(
                    """
                    SELECT r.*, a.name AS device_name, a.slug AS endpoint
                    FROM runs r JOIN appliances a ON a.id = r.appliance_id
                    WHERE r.appliance_id = ? AND r.started_at >= ?
                    ORDER BY r.started_at DESC
                    """,
                    (appliance_id, since),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT r.*, a.name AS device_name, a.slug AS endpoint
                    FROM runs r JOIN appliances a ON a.id = r.appliance_id
                    WHERE r.started_at >= ?
                    ORDER BY r.started_at DESC
                    """,
                    (since,),
                ).fetchall()

        runs = [dict(r) for r in rows]
        total_runs = len(runs)
        completed = sum(1 for r in runs if r["outcome"] == "completed")
        aborted = sum(1 for r in runs if r["outcome"] != "completed")
        total_dur = sum(int(r.get("duration_minutes") or 0) for r in runs)
        avg_dur = round(total_dur / total_runs, 1) if total_runs else 0

        by_prog_map: Dict[str, int] = {}
        by_hour = [0] * 24
        for r in runs:
            p = r["program"] or "Unknown"
            by_prog_map[p] = by_prog_map.get(p, 0) + 1
            hr = datetime.fromtimestamp(r["started_at"]).hour
            by_hour[hr] += 1

        recent = []
        for r in runs[:50]:
            recent.append(
                {
                    "run_id": r["id"],
                    "device_id": r["appliance_id"],
                    "device_name": r["device_name"],
                    "endpoint": r["endpoint"],
                    "program": r["program"],
                    "started_at": datetime.fromtimestamp(r["started_at"], tz=timezone.utc).isoformat(),
                    "duration_minutes": r["duration_minutes"],
                    "outcome": r["outcome"],
                    "target_temperature": r["target_temperature"],
                }
            )

        return {
            "total_runs": total_runs,
            "completed_runs": completed,
            "aborted_runs": aborted,
            "total_duration_minutes": total_dur,
            "avg_duration_minutes": avg_dur,
            "by_program": [{"program": k, "count": v} for k, v in sorted(by_prog_map.items(), key=lambda x: -x[1])],
            "by_hour": by_hour,
            "recent_runs": recent,
        }
