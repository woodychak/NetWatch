"""Durable local buffer (SQLite, WAL). Data survives collector restarts and central outages.

Rows are only deleted after central acknowledged them (at-least-once delivery).
"""
import json
import logging
import os
import sqlite3
import threading

log = logging.getLogger("collector.buffer")


class Buffer:
    def __init__(self, path: str, max_rows: int = 1_000_000) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.max_rows = max_rows
        self.dropped = 0
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.execute("CREATE TABLE IF NOT EXISTS queue (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                         "kind TEXT NOT NULL, payload TEXT NOT NULL)")
        self._depth = self._db.execute("SELECT count(*) FROM queue").fetchone()[0]

    def put_many(self, kind: str, items: list[dict]) -> None:
        if not items:
            return
        with self._lock:
            self._db.execute("BEGIN")
            self._db.executemany("INSERT INTO queue(kind, payload) VALUES (?, ?)",
                                 [(kind, json.dumps(i, default=str)) for i in items])
            self._db.execute("COMMIT")
            self._depth += len(items)
            if self._depth > self.max_rows:
                excess = self._depth - self.max_rows
                # drop the oldest *log* rows first; status data is small and more valuable
                cur = self._db.execute("DELETE FROM queue WHERE id IN (SELECT id FROM queue WHERE kind='logs' "
                                       "ORDER BY id LIMIT ?)", (excess,))
                self.dropped += cur.rowcount
                self._depth -= cur.rowcount
                log.warning("buffer full: dropped %d oldest log rows", cur.rowcount)

    def put(self, kind: str, item: dict) -> None:
        self.put_many(kind, [item])

    def peek(self, limit: int) -> list[tuple[int, str, dict]]:
        with self._lock:
            rows = self._db.execute("SELECT id, kind, payload FROM queue ORDER BY id LIMIT ?", (limit,)).fetchall()
        return [(i, k, json.loads(p)) for i, k, p in rows]

    def ack(self, ids: list[int]) -> None:
        if not ids:
            return
        with self._lock:
            self._db.execute("BEGIN")
            self._db.executemany("DELETE FROM queue WHERE id = ?", [(i,) for i in ids])
            self._db.execute("COMMIT")
            self._depth = max(0, self._depth - len(ids))

    def take_kind(self, kind: str) -> list[dict]:
        """Atomically remove and return every queued row of one kind (used when a site switches to
        local-only: queued raw logs are moved to the local store instead of being uploaded)."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            rows = self._db.execute("SELECT id, payload FROM queue WHERE kind = ? ORDER BY id", (kind,)).fetchall()
            self._db.execute("DELETE FROM queue WHERE kind = ?", (kind,))
            self._db.execute("COMMIT")
            self._depth = max(0, self._depth - len(rows))
        return [json.loads(p) for _, p in rows]

    def depth(self) -> int:
        return self._depth

    def close(self) -> None:
        self._db.close()
