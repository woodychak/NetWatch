"""Per-site local-log retention set in central: resolution, live apply, fallback to env defaults."""
import time
from collections import Counter

from collector.local_store import LocalLogStore, apply_retention, resolve_retention
from collector.locallogs import main as locallogs_main

D_DAYS, D_ROWS = 30, 2_000_000


def log(msg):
    return {"ts": "2026-12-12T10:00:00+00:00", "source_ip": "10.89.0.22", "hostname": "h", "app_name": "a",
            "facility": 1, "severity": 6, "message": msg, "raw": msg, "transport": "udp"}


def test_resolve_central_values_nulls_and_old_central():
    assert resolve_retention({"local_log_retention": {"days": 7, "max_rows": 50_000}}, D_DAYS, D_ROWS) == (
        7, 50_000, "central")
    assert resolve_retention({"local_log_retention": {"days": None, "max_rows": 20_000}}, D_DAYS, D_ROWS) == (
        30, 20_000, "central")
    assert resolve_retention({"local_log_retention": {"days": None, "max_rows": None}}, D_DAYS, D_ROWS) == (
        30, 2_000_000, "default")
    assert resolve_retention({"config_version": 3}, D_DAYS, D_ROWS) == (30, 2_000_000, "default")  # old central
    assert resolve_retention(None, D_DAYS, D_ROWS) == (30, 2_000_000, "default")  # no config yet
    # garbage from central never shrinks the store unexpectedly
    bad = {"local_log_retention": {"days": 0, "max_rows": "5"}}
    assert resolve_retention(bad, D_DAYS, D_ROWS) == (30, 2_000_000, "default")
    assert resolve_retention({"local_log_retention": {"days": True}}, D_DAYS, D_ROWS)[0] == 30


def test_apply_live_next_prune_uses_new_values_and_null_falls_back(tmp_path):
    store = LocalLogStore(str(tmp_path / "l.db"), retention_days=D_DAYS, max_rows=D_ROWS)
    stats = Counter()
    store.put_many([log(f"m{i}") for i in range(30_000)])
    apply_retention(store, {"local_log_retention": {"days": 2, "max_rows": 10_000}}, D_DAYS, D_ROWS, stats)
    assert (store.retention_days, store.max_rows) == (2, 10_000)
    assert stats["local_log_retention_days"] == 2 and stats["local_log_max_rows"] == 10_000
    assert stats["local_log_retention_source"] == "central"
    assert store.count() == 30_000  # nothing deleted until the next prune
    store.prune()
    assert store.count() == 10_000 and store.search("m29999") and not store.search("m0 ")
    store.prune(now=time.time() + 3 * 86400)  # older than 2 days
    assert store.count() == 0
    # central clears the setting -> back to env defaults
    apply_retention(store, {"local_log_retention": {"days": None, "max_rows": None}}, D_DAYS, D_ROWS, stats)
    assert (store.retention_days, store.max_rows) == (D_DAYS, D_ROWS)
    assert stats["local_log_retention_source"] == "default"


def test_cli_stats_shows_central_retention(tmp_path, capsys):
    import json
    (tmp_path / "config.json").write_text(json.dumps({"local_log_retention": {"days": 9, "max_rows": 12_345}}))
    LocalLogStore(str(tmp_path / "local_logs.db")).close()
    assert locallogs_main(["--db", str(tmp_path / "local_logs.db"), "stats"]) == 0
    assert "retention: 9 days / 12345 rows (central)" in capsys.readouterr().out
