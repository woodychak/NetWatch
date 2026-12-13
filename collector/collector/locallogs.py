"""Search the collector's local log store (sites with upload_logs = false).

    python -m collector.locallogs stats
    python -m collector.locallogs search "PSU failure" [--ip 10.89.0.22] [--since 1h] [--limit 50] [--json]

Runs on the collector itself; the logs never leave the customer's site.
"""
import argparse
import json
import os
import re
import sys

from .local_store import LocalLogStore, resolve_retention

SEV = ["emerg", "alert", "crit", "err", "warning", "notice", "info", "debug"]


def _duration(s: str) -> float:
    m = re.fullmatch(r"(\d+)([smhd])", s.strip())
    if not m:
        raise argparse.ArgumentTypeError("use e.g. 30m, 6h, 7d")
    return int(m[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[m[2]]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m collector.locallogs", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=os.path.join(os.environ.get("DATA_DIR", "/data"), "local_logs.db"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("stats", help="row count, oldest row, retention settings")
    sp = sub.add_parser("search", help="keyword search (all words must match, case-insensitive)")
    sp.add_argument("q", nargs="?", default="")
    sp.add_argument("--ip", default="")
    sp.add_argument("--since", type=_duration)
    sp.add_argument("--limit", type=int, default=50)
    sp.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    if not os.path.exists(a.db):
        print(f"no local log store at {a.db} (this collector has not stored logs locally yet)", file=sys.stderr)
        return 1
    try:  # retention set in central, as cached by the running collector
        with open(os.path.join(os.path.dirname(a.db), "config.json")) as f:
            cached = json.load(f)
    except (OSError, ValueError):
        cached = None
    days, rows, source = resolve_retention(cached, int(os.environ.get("LOCAL_LOG_RETENTION_DAYS", 30)),
                                           int(os.environ.get("LOCAL_LOG_MAX_ROWS", 2_000_000)))
    store = LocalLogStore(a.db, days, rows)
    try:
        if a.cmd == "stats":
            print(f"rows: {store.count()}\noldest: {store.oldest() or '-'}\n"
                  f"retention: {store.retention_days} days / {store.max_rows} rows ({source})\nfile: {a.db}")
            return 0
        rows = store.search(a.q, a.ip, a.since, a.limit)
        for r in reversed(rows):
            if a.json:
                print(json.dumps(r, ensure_ascii=False))
            else:
                sev = SEV[r["severity"]] if isinstance(r["severity"], int) and 0 <= r["severity"] < 8 else "?"
                print(f"{r['ts']}  {r['source_ip']:<15} {r['hostname'] or '-'} {r['app_name'] or '-'} "
                      f"[{sev}] {r['message']}")
        if not a.json:
            print(f"-- {len(rows)} row(s)", file=sys.stderr)
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())
