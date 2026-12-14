"""Local SQLite store: your profile, check-ins, and cached Garmin data.

Everything stays on your machine. Garmin data is cached so the dashboard
works offline and so we don't hammer Garmin's servers (they rate-limit).
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS profile (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS checkins (
    day TEXT PRIMARY KEY,           -- YYYY-MM-DD
    weight_lb REAL,
    waist_in REAL,
    sleep_quality INTEGER,          -- 1..5
    energy INTEGER,                 -- 1..5
    soreness INTEGER,               -- 1..5 (5 = very sore)
    pain INTEGER DEFAULT 0,         -- 1 = pain / niggle that changes your stride
    pain_note TEXT,
    avg_calories INTEGER,
    notes TEXT
);
CREATE TABLE IF NOT EXISTS activities (
    activity_id TEXT PRIMARY KEY,
    day TEXT,
    start_local TEXT,
    type_key TEXT,
    name TEXT,
    distance_m REAL,
    duration_s REAL,
    avg_hr REAL,
    max_hr REAL,
    elevation_gain_m REAL,
    calories REAL,
    aerobic_te REAL,
    anaerobic_te REAL,
    vo2max REAL,
    cadence REAL,
    raw TEXT
);
CREATE INDEX IF NOT EXISTS idx_act_day ON activities(day);
CREATE TABLE IF NOT EXISTS daily (
    day TEXT PRIMARY KEY,
    resting_hr REAL,
    steps REAL,
    stress_avg REAL,
    body_battery_high REAL,
    body_battery_low REAL,
    sleep_hours REAL,
    sleep_score REAL,
    hrv_last_night REAL,
    hrv_weekly_avg REAL,
    hrv_status TEXT,
    training_readiness REAL,
    weight_lb REAL,
    body_fat_pct REAL,
    vo2max REAL
);
CREATE TABLE IF NOT EXISTS snapshots (
    key TEXT PRIMARY KEY,           -- e.g. race_predictions, training_status
    fetched_at TEXT,
    payload TEXT
);
CREATE TABLE IF NOT EXISTS plan_history (
    week_start TEXT PRIMARY KEY,    -- Monday of the week the plan was frozen for
    created_at TEXT,
    planned_miles REAL,
    payload TEXT                    -- JSON of the week (days, notes, adjustments)
);
"""

CHECKIN_COLS = {"weight_lb", "waist_in", "sleep_quality", "energy", "soreness", "pain",
                "pain_note", "avg_calories", "notes"}
ACTIVITY_COLS = {"activity_id", "day", "start_local", "type_key", "name", "distance_m", "duration_s",
                 "avg_hr", "max_hr", "elevation_gain_m", "calories", "aerobic_te", "anaerobic_te",
                 "vo2max", "cadence", "raw"}

DAILY_COLS = [
    "resting_hr", "steps", "stress_avg", "body_battery_high", "body_battery_low",
    "sleep_hours", "sleep_score", "hrv_last_night", "hrv_weekly_avg", "hrv_status",
    "training_readiness", "weight_lb", "body_fat_pct", "vo2max",
]


def _checked(cols, allowed) -> list[str]:  # (bandit B608 nosec lines below rely on this)
    """SQL values are always bound parameters; column names can't be, so they must
    come from a fixed allow-list. Anything else is a programming error, not data."""
    bad = set(cols) - set(allowed)
    if bad:
        raise ValueError(f"unknown column(s): {sorted(bad)}")
    return list(cols)


class Store:
    def __init__(self, path: Path | str | None = None):
        self.path = Path(path or config.DB_PATH)
        # Health data: owner-only access (dir 700, file 600).
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self.path.exists():
            os.close(os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600))
        with self.conn() as c:
            c.executescript(SCHEMA)
        for f in (self.path, *self.path.parent.glob(self.path.name + "-*")):
            try:
                f.chmod(0o600)
            except OSError:  # e.g. filesystems without POSIX permissions
                pass

    @contextmanager
    def conn(self) -> Iterator[sqlite3.Connection]:
        c = sqlite3.connect(self.path)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        finally:
            c.close()

    # ---------- profile ----------
    def get_profile(self) -> dict[str, Any]:
        with self.conn() as c:
            rows = c.execute("SELECT key, value FROM profile").fetchall()
        return {r["key"]: json.loads(r["value"]) for r in rows}

    def set_profile(self, **values: Any) -> None:
        with self.conn() as c:
            c.executemany(
                "INSERT INTO profile(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                [(k, json.dumps(v)) for k, v in values.items()],
            )

    def has_profile(self) -> bool:
        return "weight_lb" in self.get_profile()

    # ---------- check-ins ----------
    def save_checkin(self, day: str, **fields: Any) -> None:
        cols = ["day", *_checked(fields.keys(), CHECKIN_COLS)]
        placeholders = ",".join("?" for _ in cols)
        updates = ",".join(f"{k}=excluded.{k}" for k in fields)
        with self.conn() as c:
            c.execute(
                f"INSERT INTO checkins({','.join(cols)}) VALUES({placeholders}) "  # nosec B608
                f"ON CONFLICT(day) DO UPDATE SET {updates}",
                [day, *fields.values()],
            )

    def checkins(self) -> list[dict[str, Any]]:
        with self.conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM checkins ORDER BY day")]

    # ---------- activities ----------
    def upsert_activities(self, rows: list[dict[str, Any]]) -> int:
        if not rows:
            return 0
        cols = _checked(rows[0].keys(), ACTIVITY_COLS)
        with self.conn() as c:
            c.executemany(
                f"INSERT OR REPLACE INTO activities({','.join(cols)}) "
                f"VALUES({','.join('?' for _ in cols)})",
                [[r.get(k) for k in cols] for r in rows],
            )
        return len(rows)

    def activities(self, since: str | None = None) -> list[dict[str, Any]]:
        q, args = "SELECT * FROM activities", []
        if since:
            q += " WHERE day >= ?"
            args.append(since)
        with self.conn() as c:
            return [dict(r) for r in c.execute(q + " ORDER BY start_local", args)]

    # ---------- daily metrics ----------
    def upsert_daily(self, day: str, **fields: Any) -> None:
        fields = {k: v for k, v in fields.items() if k in DAILY_COLS and v is not None}
        if not fields:
            return
        cols = ["day", *_checked(fields, DAILY_COLS)]
        updates = ",".join(f"{k}=excluded.{k}" for k in fields)
        with self.conn() as c:
            c.execute(
                f"INSERT INTO daily({','.join(cols)}) VALUES({','.join('?' for _ in cols)}) "  # nosec B608
                f"ON CONFLICT(day) DO UPDATE SET {updates}",
                [day, *fields.values()],
            )

    def daily(self, since: str | None = None) -> list[dict[str, Any]]:
        q, args = "SELECT * FROM daily", []
        if since:
            q += " WHERE day >= ?"
            args.append(since)
        with self.conn() as c:
            return [dict(r) for r in c.execute(q + " ORDER BY day", args)]

    def last_synced_day(self) -> str | None:
        with self.conn() as c:
            r = c.execute("SELECT MAX(day) AS d FROM daily").fetchone()
        return r["d"] if r else None

    # ---------- snapshots ----------
    def save_snapshot(self, key: str, payload: Any, fetched_at: str) -> None:
        with self.conn() as c:
            c.execute(
                "INSERT OR REPLACE INTO snapshots(key, fetched_at, payload) VALUES(?,?,?)",
                (key, fetched_at, json.dumps(payload, default=str)),
            )

    def snapshot(self, key: str) -> Any:
        with self.conn() as c:
            r = c.execute("SELECT payload FROM snapshots WHERE key=?", (key,)).fetchone()
        return json.loads(r["payload"]) if r else None

    # ---------- plan history ----------
    def freeze_week(self, week_start: str, created_at: str, planned_miles: float, payload: Any) -> None:
        """Store the plan for a week once, so compliance is measured against
        what was actually prescribed rather than a plan that later adapted."""
        with self.conn() as c:
            c.execute(
                "INSERT OR IGNORE INTO plan_history(week_start, created_at, planned_miles, payload) "
                "VALUES(?,?,?,?)",
                (week_start, created_at, planned_miles, json.dumps(payload, default=str)),
            )

    def plan_history(self) -> list[dict[str, Any]]:
        with self.conn() as c:
            rows = c.execute("SELECT * FROM plan_history ORDER BY week_start").fetchall()
        return [{**dict(r), "payload": json.loads(r["payload"])} for r in rows]

    def reset_plan_week(self, week_start: str) -> None:
        with self.conn() as c:
            c.execute("DELETE FROM plan_history WHERE week_start=?", (week_start,))
