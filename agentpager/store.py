"""SQLite audit trail: every event, every decision, every remote task."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from .models import Event, Task, Verdict

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY, ts REAL, agent TEXT, kind TEXT, title TEXT,
    session_id TEXT, cwd TEXT, json TEXT
);
CREATE TABLE IF NOT EXISTS decisions (
    event_id TEXT PRIMARY KEY, ts REAL, decision TEXT, reason TEXT, by TEXT
);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY, created REAL, agent TEXT, project TEXT, status TEXT, json TEXT
);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
"""


class Store:
    def __init__(self, path: Path | str):
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)

    def add_event(self, e: Event) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO events VALUES (?,?,?,?,?,?,?,?)",
                (e.id, e.ts, e.agent, str(e.kind), e.title, e.session_id, e.cwd, json.dumps(e.to_dict())),
            )

    def add_decision(self, event_id: str, v: Verdict) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO decisions VALUES (?,?,?,?,?)",
                (event_id, time.time(), str(v.decision), v.reason, v.by),
            )

    def upsert_task(self, t: Task) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO tasks VALUES (?,?,?,?,?,?)",
                (t.id, t.created, t.agent, t.project, t.status, json.dumps(t.to_dict())),
            )

    def recent(self, limit: int = 20) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                """SELECT e.json, d.decision, d.by FROM events e
                   LEFT JOIN decisions d ON d.event_id = e.id
                   ORDER BY e.ts DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        out = []
        for ej, decision, by in rows:
            d = json.loads(ej)
            d["decision"], d["decided_by"] = decision, by
            out.append(d)
        return out

    def tasks(self, limit: int = 20) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT json FROM tasks ORDER BY created DESC LIMIT ?", (limit,)).fetchall()
        return [json.loads(r[0]) for r in rows]
