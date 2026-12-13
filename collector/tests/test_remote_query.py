"""On-demand search of the local log store from the central UI (long-poll worker + store.query)."""
import asyncio
import json
import time

import pytest

from collector.local_store import LocalLogStore
from collector.remote_query import RemoteQueryWorker, run_query
from collections import Counter


def log(msg, ip="10.89.0.22", sev=2):
    return {"ts": "2026-12-12T10:00:00+00:00", "source_ip": ip, "hostname": "sg-db01-xcc", "app_name": "XCC",
            "facility": 1, "severity": sev, "message": msg, "raw": f"<10>{msg}", "transport": "udp"}


@pytest.fixture
def store(tmp_path):
    s = LocalLogStore(str(tmp_path / "local_logs.db"))
    s.put_many([log("PSU failure: PSU 1 lost input power", sev=2),
                log("interface Gi1/0/1 up", ip="10.89.0.21", sev=5),
                log("HA failover: member 2 active", ip="10.89.1.5", sev=1),
                log("psu FAILURE again", ip="10.89.0.22", sev=4)])
    yield s
    s.close()


def test_store_query_filters(store):
    msgs = lambda res: [r["message"] for r in res["rows"]]
    assert msgs(store.query(q="psu failure")) == ["psu FAILURE again", "PSU failure: PSU 1 lost input power"]
    assert msgs(store.query(q="psu", max_severity=3)) == ["PSU failure: PSU 1 lost input power"]
    assert len(store.query(ip="10.89.0.0/24")["rows"]) == 3          # CIDR
    assert msgs(store.query(ip="10.89.1.*")) == ["HA failover: member 2 active"]  # prefix
    assert len(store.query(ip="10.89.0.21")["rows"]) == 1            # exact
    assert store.query(start=time.time() + 60)["rows"] == []         # time range on receive time
    assert len(store.query(end=time.time() + 60, since_seconds=3600)["rows"]) == 4
    res = store.query(limit=2)
    assert len(res["rows"]) == 2 and res["total"] == 4 and res["truncated"] is True
    res = store.query(limit=2, total_cap=3)
    assert res["total"] == 3 and res["total_capped"] is True
    res = store.query(q="interface")
    assert res["total"] == 1 and res["truncated"] is False
    assert set(res["rows"][0]) == {"ts", "source_ip", "hostname", "app_name", "severity", "message"}  # no raw


def test_run_query_maps_central_filters_and_reports_errors(store):
    res = run_query(store, {"id": "x", "q": "failure", "ip": "10.89.0.0/24", "since_minutes": 60,
                            "from": "2000-01-01T00:00:00Z", "to": None, "max_severity": 3, "limit": 9999})
    assert [r["message"] for r in res["rows"]] == ["PSU failure: PSU 1 lost input power"]
    assert res["store_rows"] == 4 and res["oldest"] and not res.get("error")
    bad = run_query(store, {"id": "x", "ip": "not/a/cidr"})
    assert bad["rows"] == [] and "ValueError" in bad["error"]


class Resp:
    def __init__(self, data, code=200):
        self.status_code, self._data = code, data

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeCentral:
    def __init__(self, queries, code=200):
        self.queries, self.code, self.posts, self.gets = queries, code, [], []

    async def get(self, path, params=None, timeout=None):
        self.gets.append((path, params, timeout))
        return Resp({"queries": self.queries}, self.code)

    async def post(self, path, body):
        self.posts.append((path, body))
        return Resp({"ok": True})


def test_worker_long_polls_and_posts_rows(store):
    central = FakeCentral([{"id": "q1", "q": "HA failover", "limit": 10}])
    stats = Counter()
    n = asyncio.run(RemoteQueryWorker(central, store, stats).poll_once())
    assert n == 1 and stats["remote_log_queries"] == 1
    path, params, timeout = central.gets[0]
    assert path == "/agent/v1/log-queries" and params == {"wait": 25} and timeout > 25  # longer than the hold
    ppath, body = central.posts[0]
    assert ppath == "/agent/v1/log-queries/q1/result"
    assert [r["message"] for r in body["rows"]] == ["HA failover: member 2 active"]
    assert "raw" not in json.dumps(body["rows"][0])


def test_worker_old_central_is_detected(store):
    with pytest.raises(NotImplementedError):
        asyncio.run(RemoteQueryWorker(FakeCentral([], code=404), store, Counter()).poll_once())


def test_worker_idle_poll_sends_nothing(store):
    central = FakeCentral([])
    assert asyncio.run(RemoteQueryWorker(central, store, Counter()).poll_once()) == 0
    assert central.posts == []
