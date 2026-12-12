"""Local-only log mode on the collector: local store + retention, local keyword alerts, routing,
and what the forwarder actually sends to central in both modes."""
import asyncio
import json
from collections import Counter

from collector.buffer import Buffer
from collector.config import Config
from collector.forwarder import Forwarder
from collector.local_alerts import LocalAlerter
from collector.local_store import LocalLogStore
from collector.locallogs import main as locallogs_main
from collector.logmode import LogRouter

RULES = [{"id": 4, "name": "PSU failure", "keyword": "PSU failure", "max_severity": None, "cooldown_seconds": 300},
         {"id": 3, "name": "HA failover", "keyword": "HA failover", "max_severity": 3, "cooldown_seconds": 300}]


def log(msg, ip="10.89.0.22", sev=2):
    return {"ts": "2026-12-12T10:00:00+00:00", "source_ip": ip, "hostname": "sg-db01-xcc", "app_name": "XCC",
            "facility": 1, "severity": sev, "message": msg, "raw": f"<10>{msg}", "transport": "udp"}


def make(tmp_path, upload):
    stats = Counter()
    buf = Buffer(str(tmp_path / "buffer.db"))
    store = LocalLogStore(str(tmp_path / "local_logs.db"), retention_days=30, max_rows=1000)
    router = LogRouter(buf, store, stats)
    router.apply_config({"upload_logs": upload, "keyword_rules": RULES})
    return router, buf, store, stats


def kinds(buf):
    return Counter(k for _, k, _ in buf.peek(10_000))


# ------------------------------------------------------------------ local store
def test_local_store_search_and_retention(tmp_path):
    s = LocalLogStore(str(tmp_path / "l.db"), retention_days=7, max_rows=5)
    s.put_many([log(f"line {i} PSU failure" if i % 2 else f"line {i} ok") for i in range(4)])
    assert s.count() == 4
    assert [r["message"] for r in s.search("psu FAILURE")] == ["line 3 PSU failure", "line 1 PSU failure"]
    assert s.search("100%") == []  # LIKE wildcards are escaped
    s.put_many([log(f"more {i}") for i in range(4)])  # 8 rows > max 5
    s.prune()
    assert s.count() == 5 and s.pruned == 3
    assert s.search("line 0") == []  # oldest dropped first
    import time
    s.prune(now=time.time() + 8 * 86400)  # everything older than 7 days
    assert s.count() == 0


def test_local_store_hard_cap_without_waiting_for_prune(tmp_path):
    s = LocalLogStore(str(tmp_path / "l.db"), retention_days=30, max_rows=100)
    for _ in range(5):
        s.put_many([log("x")] * 50)
    assert s.count() <= 105  # never more than 5 % above the cap


# ------------------------------------------------------------------ local alerts
def test_local_alerter_semantics_and_no_log_text():
    t = [0.0]
    a = LocalAlerter(clock=lambda: t[0])
    a.set_rules(RULES)
    ev = a.match([log("hk PSU failure: PSU 2 lost power"), log("psu FAILURE again"),
                  log("HA failover", sev=5),  # severity 5 > max_severity 3: ignored
                  log("PSU failure", ip="10.89.0.13")])
    assert sorted((e["rule_id"], e["source_ip"], e["match_count"]) for e in ev) == [
        (4, "10.89.0.13", 1), (4, "10.89.0.22", 2)]
    assert all("message" not in e and "raw" not in e for e in ev)
    assert all(len(e["event_id"]) == 32 for e in ev)
    t[0] = 100
    assert a.match([log("PSU failure")]) == []  # cooldown 300 s per (rule, source)
    t[0] = 301
    assert len(a.match([log("PSU failure")])) == 1
    a.set_rules([])
    assert a.match([log("PSU failure")]) == []


# ------------------------------------------------------------------ routing
def test_local_only_mode_keeps_logs_and_queues_only_alerts(tmp_path):
    router, buf, store, stats = make(tmp_path, upload=False)
    router.route([log("PSU failure: PSU 1 lost input power"), log("link up")])
    assert store.count() == 2
    assert kinds(buf) == {"alerts": 1}  # no raw log queued for central
    alert = buf.peek(1)[0][2]
    assert alert["rule_id"] == 4 and "lost input power" not in json.dumps(alert)
    assert stats["log_mode"] == "local" and stats["local_logs_stored"] == 2


def test_upload_mode_is_unchanged(tmp_path):
    router, buf, store, _ = make(tmp_path, upload=True)
    router.route([log("PSU failure: PSU 1 lost input power"), log("link up")])
    assert kinds(buf) == {"logs": 2} and store.count() == 0  # central does the keyword matching


def test_unknown_mode_is_local_only(tmp_path):
    stats = Counter()
    buf, store = Buffer(str(tmp_path / "b.db")), LocalLogStore(str(tmp_path / "l.db"))
    router = LogRouter(buf, store, stats)
    router.route([log("before any config")])
    assert kinds(buf) == {} and store.count() == 1
    router.apply_config({"config_version": 1})  # central without the setting -> stays local
    assert router.upload_logs is False


def test_switch_to_local_moves_queued_logs(tmp_path):
    router, buf, store, _ = make(tmp_path, upload=True)
    router.route([log("PSU failure x"), log("y")])
    buf.put("metrics", {"device_id": 1})
    router.apply_config({"upload_logs": False, "keyword_rules": RULES})
    assert kinds(buf) == {"metrics": 1, "alerts": 1}  # queued raw logs moved, matched locally
    assert store.count() == 2


# ------------------------------------------------------------------ what goes over the wire
class FakeResp:
    def __init__(self, data, code=200):
        self.status_code, self._data, self.text = code, data, json.dumps(data)

    def json(self):
        return self._data

    def raise_for_status(self):
        pass


class FakeCentral:
    def __init__(self, drop_logs=False):
        self.calls = []
        self.drop_logs = drop_logs

    async def post(self, path, body):
        self.calls.append((path, body))
        if path == "/agent/v1/alerts":
            return FakeResp({"accepted": len(body["alerts"]), "duplicate": 0, "ignored": 0})
        if self.drop_logs and body["logs"]:
            return FakeResp({"accepted": {"logs": 0}, "upload_logs": False, "logs_dropped": len(body["logs"]),
                             "detail": "local-only"})
        return FakeResp({"accepted": {"logs": len(body["logs"])}, "upload_logs": True})

    async def get(self, path):
        return FakeResp({"config_version": 9, "upload_logs": False, "keyword_rules": RULES})


def fwd(tmp_path, router, buf, central, stats):
    cfg = Config()
    cfg.data_dir = str(tmp_path)
    configs = []

    def on_config(c):
        configs.append(c)
        router.apply_config(c)

    async def unknown():
        pass

    return Forwarder(cfg, central, buf, stats, on_config, unknown, router), configs


def sent_log_messages(central):
    return [l["message"] for p, b in central.calls if p == "/agent/v1/ingest" for l in b["logs"]]


def test_forwarder_local_only_sends_status_and_alerts_but_zero_logs(tmp_path):
    router, buf, store, stats = make(tmp_path, upload=False)
    router.route([log("PSU failure: PSU 1 lost input power"), log("interface Gi1/0/1 up")])
    buf.put("metrics", {"device_id": 1, "ts": "t", "source": "redfish", "reachable": True})
    buf.put("url_checks", {"monitor_id": 1, "ts": "t", "ok": True})
    central = FakeCentral()
    f, _ = fwd(tmp_path, router, buf, central, stats)
    asyncio.run(f.upload_once())
    paths = [p for p, _ in central.calls]
    assert paths == ["/agent/v1/alerts", "/agent/v1/ingest"]
    assert sent_log_messages(central) == []  # central receives 0 raw logs
    ingest = central.calls[1][1]
    assert len(ingest["metrics"]) == 1 and len(ingest["url_checks"]) == 1
    assert "lost input power" not in json.dumps(central.calls)
    assert buf.depth() == 0 and stats["local_alerts_sent"] == 1 and store.count() == 2


def test_forwarder_upload_mode_sends_logs(tmp_path):
    router, buf, _, stats = make(tmp_path, upload=True)
    router.route([log("PSU failure: PSU 1 lost input power")])
    central = FakeCentral()
    f, _ = fwd(tmp_path, router, buf, central, stats)
    asyncio.run(f.upload_once())
    assert [p for p, _ in central.calls] == ["/agent/v1/ingest"]
    assert sent_log_messages(central) == ["PSU failure: PSU 1 lost input power"]


def test_forwarder_keeps_logs_central_dropped_and_refreshes_config(tmp_path):
    # collector still believes "upload" (stale config) but central says the site is local-only
    router, buf, store, stats = make(tmp_path, upload=True)
    router.route([log("PSU failure: stale-config line")])
    central = FakeCentral(drop_logs=True)
    f, configs = fwd(tmp_path, router, buf, central, stats)
    asyncio.run(f.upload_once())
    assert store.count() == 1  # not lost: kept locally
    assert configs and router.upload_logs is False  # config refreshed -> now local-only
    # central never matched those logs, so the collector does: the PSU alert is not lost
    assert kinds(buf) == {"alerts": 1}


def test_locallogs_cli(tmp_path, capsys):
    s = LocalLogStore(str(tmp_path / "local_logs.db"))
    s.put_many([log("PSU failure: PSU 2"), log("other")])
    s.close()
    assert locallogs_main(["--db", str(tmp_path / "local_logs.db"), "search", "psu", "--since", "1h"]) == 0
    out = capsys.readouterr().out
    assert "PSU failure: PSU 2" in out and "other" not in out
    assert locallogs_main(["--db", str(tmp_path / "local_logs.db"), "stats"]) == 0
    assert "rows: 2" in capsys.readouterr().out
