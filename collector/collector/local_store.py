"""Local log store for local-only sites (upload_logs = false).

Raw logs live only here, on the customer's collector, in SQLite (WAL). Retention is enforced by age
and by row count so the disk cannot fill up; deleted pages are reused, keeping the file bounded.
"""
import functools
import ipaddress
import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone

log = logging.getLogger("collector.local_store")

COLUMNS = ("ts", "source_ip", "hostname", "app_name", "facility", "severity", "message", "raw", "transport")


@functools.lru_cache(maxsize=32)
def _net(net: str):
    return ipaddress.ip_network(net, strict=False)


def _ip_in_net(ip: str | None, net: str) -> int:
    try:
        return int(ipaddress.ip_address(ip or "") in _net(net))
    except ValueError:
        return 0


class LocalLogStore:
    def __init__(self, path: str, retention_days: int = 30, max_rows: int = 2_000_000) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.path, self.retention_days, self.max_rows = path, retention_days, max_rows
        self.pruned = 0
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.create_function("ip_in_net", 2, _ip_in_net, deterministic=True)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS logs (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, "
            "received_at REAL NOT NULL, source_ip TEXT, hostname TEXT, app_name TEXT, facility INTEGER, "
            "severity INTEGER, message TEXT, raw TEXT, transport TEXT)")
        self._db.execute("CREATE INDEX IF NOT EXISTS logs_received ON logs(received_at)")
        self._count = self._db.execute("SELECT count(*) FROM logs").fetchone()[0]
        self._since_prune = 0

    def put_many(self, items: list[dict]) -> None:
        if not items:
            return
        now = time.time()
        rows = [(str(i.get("ts", "")), now, *(i.get(c) for c in COLUMNS[1:])) for i in items]
        with self._lock:
            self._db.execute("BEGIN")
            self._db.executemany(
                "INSERT INTO logs (ts, received_at, source_ip, hostname, app_name, facility, severity, message, "
                "raw, transport) VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
            self._db.execute("COMMIT")
            self._count += len(rows)
            self._since_prune += len(rows)
        # cheap guard between the periodic prunes: never exceed max_rows by more than 5 %
        if self._count > self.max_rows * 1.05 or self._since_prune > 50_000:
            self.prune()

    def prune(self, now: float | None = None) -> int:
        """Delete rows older than retention_days, then the oldest rows above max_rows."""
        now = now or time.time()
        with self._lock:
            n = self._db.execute("DELETE FROM logs WHERE received_at < ?",
                                 (now - self.retention_days * 86400,)).rowcount
            excess = self._db.execute("SELECT count(*) FROM logs").fetchone()[0] - self.max_rows
            if excess > 0:
                n += self._db.execute("DELETE FROM logs WHERE id IN (SELECT id FROM logs ORDER BY id LIMIT ?)",
                                      (excess,)).rowcount
            self._count = self._db.execute("SELECT count(*) FROM logs").fetchone()[0]
            self._since_prune = 0
        if n:
            self.pruned += n
            log.info("local log retention: pruned %d rows (%d kept)", n, self._count)
        return n

    def search(self, q: str = "", ip: str = "", since_seconds: float | None = None, limit: int = 50) -> list[dict]:
        return self.query(q=q, ip=ip, since_seconds=since_seconds, limit=limit)["rows"]

    def query(self, q: str = "", ip: str = "", since_seconds: float | None = None, start: float | None = None,
              end: float | None = None, max_severity: int | None = None, limit: int = 50,
              total_cap: int = 10_000) -> dict:
        """Search newest first. ip: exact, prefix* or CIDR. start/end/since: receive time (epoch seconds).

        Returns rows plus total (counted up to total_cap) and whether more rows matched than returned."""
        where, params = [], []
        for word in q.split()[:8]:
            where.append("lower(message) LIKE ? ESCAPE '\\'")
            params.append("%" + word.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        ip = (ip or "").strip()
        if ip:
            if "/" in ip:
                net = ipaddress.ip_network(ip, strict=False)  # ValueError on garbage -> reported to caller
                where.append("ip_in_net(source_ip, ?)")
                params.append(str(net))
            elif ip.endswith("*"):
                where.append("source_ip LIKE ? ESCAPE '\\'")
                params.append(ip.rstrip("*").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
            else:
                where.append("source_ip = ?")
                params.append(ip)
        if since_seconds:
            start = max(start or 0, time.time() - since_seconds)
        if start:
            where.append("received_at >= ?")
            params.append(start)
        if end:
            where.append("received_at <= ?")
            params.append(end)
        if max_severity is not None:
            where.append("severity <= ?")
            params.append(int(max_severity))
        cond = (" WHERE " + " AND ".join(where)) if where else ""
        limit = max(1, int(limit))
        with self._lock:
            rows = self._db.execute("SELECT ts, source_ip, hostname, app_name, severity, message FROM logs"
                                    + cond + " ORDER BY id DESC LIMIT ?", (*params, limit)).fetchall()
            if len(rows) < limit:
                total = len(rows)
            else:
                total = self._db.execute(f"SELECT count(*) FROM (SELECT 1 FROM logs{cond} LIMIT ?)",
                                         (*params, total_cap + 1)).fetchone()[0]
        cols = ("ts", "source_ip", "hostname", "app_name", "severity", "message")
        return {"rows": [dict(zip(cols, r)) for r in rows], "total": min(total, total_cap),
                "total_capped": total > total_cap, "truncated": total > len(rows)}

    def set_retention(self, retention_days: int, max_rows: int) -> bool:
        """Change retention live (no restart). The next prune uses the new values. Returns True if changed."""
        with self._lock:
            changed = (retention_days, max_rows) != (self.retention_days, self.max_rows)
            self.retention_days, self.max_rows = retention_days, max_rows
        return changed

    def count(self) -> int:
        return self._count

    def oldest(self) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT min(received_at) FROM logs").fetchone()
        if not row or row[0] is None:
            return None
        return datetime.fromtimestamp(row[0], timezone.utc).isoformat(timespec="seconds")

    def close(self) -> None:
        self._db.close()


RETENTION_DAYS_RANGE = (1, 3650)
MAX_ROWS_RANGE = (10_000, 100_000_000)


def resolve_retention(cfg: dict | None, default_days: int, default_rows: int) -> tuple[int, int, str]:
    """Effective (days, max_rows, source) from the central config's ``local_log_retention``.

    null / missing (older central) / out-of-range values fall back to the collector's env defaults
    (LOCAL_LOG_RETENTION_DAYS / LOCAL_LOG_MAX_ROWS). source = "central" if any value came from central."""
    section = (cfg or {}).get("local_log_retention") or {}
    days, rows, source = default_days, default_rows, "default"

    def pick(key, lo_hi):
        v = section.get(key)
        if v is None:
            return None
        if isinstance(v, bool) or not isinstance(v, int) or not lo_hi[0] <= v <= lo_hi[1]:
            log.warning("ignoring invalid local_log_retention.%s=%r from central; using collector default", key, v)
            return None
        return v

    if (d := pick("days", RETENTION_DAYS_RANGE)) is not None:
        days, source = d, "central"
    if (r := pick("max_rows", MAX_ROWS_RANGE)) is not None:
        rows, source = r, "central"
    return days, rows, source


def apply_retention(store: "LocalLogStore", cfg: dict | None, default_days: int, default_rows: int, stats) -> None:
    days, rows, source = resolve_retention(cfg, default_days, default_rows)
    if store.set_retention(days, rows):
        log.warning("local log retention: %d days / %d rows (%s)", days, rows,
                    "set centrally" if source == "central" else "collector default")
    stats["local_log_retention_days"], stats["local_log_max_rows"] = days, rows
    stats["local_log_retention_source"] = source
