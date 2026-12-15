"""SQLite outbox: every accepted webhook is written here before we answer 2xx.

Statuses: pending -> delivered, or pending -> dead after the last attempt or a
permanent error. (source, event_id) is UNIQUE, so a provider re-sending the
same event is stored once and delivered once.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    event_id TEXT NOT NULL,
    received_at REAL NOT NULL,
    body BLOB NOT NULL,
    content_type TEXT NOT NULL DEFAULT 'application/json',
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL,
    last_error TEXT,
    delivered_at REAL,
    UNIQUE (source, event_id)
);
CREATE INDEX IF NOT EXISTS ix_due ON events (status, next_attempt_at);
CREATE TABLE IF NOT EXISTS rejections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    reason TEXT NOT NULL,
    at REAL NOT NULL
);
"""


@dataclass
class Event:
    id: int
    source: str
    event_id: str
    received_at: float
    body: bytes
    content_type: str
    status: str
    attempts: int
    next_attempt_at: float
    last_error: str | None
    delivered_at: float | None

    def summary(self) -> dict:
        return {
            "id": self.id, "source": self.source, "event_id": self.event_id,
            "status": self.status, "attempts": self.attempts,
            "received_at": self.received_at, "next_attempt_at": self.next_attempt_at,
            "last_error": self.last_error, "delivered_at": self.delivered_at,
            "bytes": len(self.body),
        }


class Store:
    def __init__(self, path: str = ":memory:"):
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            if path != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)

    def close(self) -> None:
        self._db.close()

    @staticmethod
    def _event(row) -> Event:
        return Event(**{k: row[k] for k in row.keys()})

    def add(self, source: str, event_id: str, body: bytes, now: float,
            content_type: str = "application/json") -> tuple[Event, bool]:
        """Insert an event. Returns (event, duplicate)."""
        with self._lock:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO events (source, event_id, received_at, body, content_type, next_attempt_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (source, event_id, now, body, content_type, now),
            )
            duplicate = cur.rowcount == 0
            row = self._db.execute(
                "SELECT * FROM events WHERE source = ? AND event_id = ?", (source, event_id)
            ).fetchone()
        return self._event(row), duplicate

    def reject(self, source: str, reason: str, now: float) -> None:
        with self._lock:
            self._db.execute("INSERT INTO rejections (source, reason, at) VALUES (?, ?, ?)",
                             (source, reason, now))

    def get(self, id_: int) -> Event | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM events WHERE id = ?", (id_,)).fetchone()
        return self._event(row) if row else None

    def due(self, now: float, limit: int = 50) -> list[Event]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM events WHERE status = 'pending' AND next_attempt_at <= ?"
                " ORDER BY next_attempt_at, id LIMIT ?", (now, limit)).fetchall()
        return [self._event(r) for r in rows]

    def mark_delivered(self, id_: int, now: float) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE events SET status='delivered', attempts=attempts+1, delivered_at=?, last_error=NULL"
                " WHERE id=?", (now, id_))

    def mark_retry(self, id_: int, error: str, next_at: float) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE events SET attempts=attempts+1, last_error=?, next_attempt_at=? WHERE id=?",
                (error[:500], next_at, id_))

    def mark_dead(self, id_: int, error: str) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE events SET status='dead', attempts=attempts+1, last_error=? WHERE id=?",
                (error[:500], id_))

    def requeue(self, id_: int, now: float) -> bool:
        """Send a dead event back to the queue with a fresh attempt budget."""
        with self._lock:
            cur = self._db.execute(
                "UPDATE events SET status='pending', attempts=0, next_attempt_at=?, last_error=NULL"
                " WHERE id=? AND status='dead'", (now, id_))
        return cur.rowcount == 1

    def list(self, status: str | None = None, limit: int = 100) -> list[Event]:
        sql, args = "SELECT * FROM events", []
        if status:
            sql += " WHERE status = ?"
            args.append(status)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [self._event(r) for r in rows]

    def stats(self) -> dict:
        with self._lock:
            counts = dict(self._db.execute(
                "SELECT status, COUNT(*) FROM events GROUP BY status").fetchall())
            rejected = dict(self._db.execute(
                "SELECT reason, COUNT(*) FROM rejections GROUP BY reason").fetchall())
        return {
            "pending": counts.get("pending", 0),
            "delivered": counts.get("delivered", 0),
            "dead": counts.get("dead", 0),
            "rejected": rejected,
        }


def to_json(events: list[Event]) -> str:
    return json.dumps([e.summary() for e in events], indent=2)
