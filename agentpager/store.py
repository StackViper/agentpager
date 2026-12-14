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
CREATE TABLE IF NOT EXISTS rules (id TEXT PRIMARY KEY, created REAL, json TEXT);
CREATE TABLE IF NOT EXISTS approvals_seen (key TEXT PRIMARY KEY, count INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS nightshift (id TEXT PRIMARY KEY, created REAL, json TEXT);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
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

    def save_rule(self, r: dict) -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO rules VALUES (?,?,?)", (r["id"], r["created"], json.dumps(r)))

    def delete_rule(self, rule_id: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM rules WHERE id = ?", (rule_id,))

    def load_rules(self) -> list[dict]:
        with self._lock:
            return [json.loads(r[0]) for r in self._db.execute("SELECT json FROM rules ORDER BY created")]

    def bump_seen(self, key: str) -> int:
        with self._lock:
            self._db.execute("INSERT INTO approvals_seen VALUES (?, 1) "
                             "ON CONFLICT(key) DO UPDATE SET count = count + 1", (key,))
            return self._db.execute("SELECT count FROM approvals_seen WHERE key = ?", (key,)).fetchone()[0]

    def seen(self, key: str) -> int:
        with self._lock:
            row = self._db.execute("SELECT count FROM approvals_seen WHERE key = ?", (key,)).fetchone()
            return row[0] if row else 0

    def save_queue_item(self, item: dict) -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO nightshift VALUES (?,?,?)",
                             (item["id"], item["created"], json.dumps(item)))

    def delete_queue_item(self, item_id: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM nightshift WHERE id = ?", (item_id,))

    def load_queue(self) -> list[dict]:
        with self._lock:
            return [json.loads(r[0]) for r in self._db.execute("SELECT json FROM nightshift ORDER BY created")]

    def get_kv(self, key: str) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
            return row[0] if row else None

    def set_kv(self, key: str, value: str) -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (key, value))

    def events_since(self, ts: float) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                """SELECT e.json, d.decision, d.by FROM events e
                   LEFT JOIN decisions d ON d.event_id = e.id
                   WHERE e.ts >= ? ORDER BY e.ts""", (ts,)).fetchall()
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
