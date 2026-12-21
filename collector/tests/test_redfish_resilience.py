"""0.6.1: slow iDRAC Redfish must not fail polls. Patient timeout, few concurrent requests, storage detail
refreshed rarely and never failing the poll; SNMP and Redfish reported per source, devices scheduled apart."""
import asyncio
from collections import Counter

import httpx
import pytest

from collector import config, pollers, redfish_poller
from collector.redfish_poller import DETAIL_SECONDS

from .test_redfish_snmpv3 import dell_tree

DEV = {"id": 13, "name": "SAICSCUAT-idrac", "redfish": {"url": "https://bmc", "username": "u", "password": "p"}}


def run_poll(handler, dev=DEV):
    real = httpx.AsyncClient
    seen = {}

    class Client(real):
        def __init__(self, **kw):
            kw.pop("verify", None)
            seen["timeout"] = kw.get("timeout")
            super().__init__(transport=httpx.MockTransport(handler), **kw)

    redfish_poller.httpx.AsyncClient = Client
    try:
        return asyncio.run(redfish_poller.poll(dev)), seen
    finally:
        redfish_poller.httpx.AsyncClient = real


def serve(tree, broken=lambda path: False, exc=httpx.ReadTimeout):
    def handler(req: httpx.Request):
        if broken(req.url.path):
            raise exc("timed out", request=req)
        body = tree.get(req.url.path)
        return httpx.Response(200, json=body) if body is not None else httpx.Response(404)
    return handler


def expire(dev_id=DEV["id"]):
    ts, detail = redfish_poller._detail[dev_id]
    redfish_poller._detail[dev_id] = (ts - DETAIL_SECONDS - 1, detail)


@pytest.fixture(autouse=True)
def _clear():
    redfish_poller._detail.clear()
    yield
    redfish_poller._detail.clear()


def test_defaults_are_patient_and_gentle():
    assert config.VERSION == "0.6.1"
    assert redfish_poller.TIMEOUT_SECONDS >= 20.0
    assert redfish_poller.poll.__defaults__ == (redfish_poller.TIMEOUT_SECONDS,)
    assert redfish_poller.MAX_CONCURRENT <= 2
    assert redfish_poller.DETAIL_SECONDS >= 300
    api = redfish_poller.Api(None, "https://bmc")
    assert api.sem._value == redfish_poller.MAX_CONCURRENT
    _, seen = run_poll(serve(dell_tree()))
    assert seen["timeout"] == redfish_poller.TIMEOUT_SECONDS


def test_at_most_two_concurrent_requests_per_device():
    tree, live, peak = dell_tree(), [0], [0]
    st = "/redfish/v1/Systems/System.Embedded.1/Storage/RAID.SL.3-1"
    for i in range(2, 10):  # more drives to fetch in parallel
        tree[st]["Drives"].append({"@odata.id": f"{st}/Drives/{i}"})
        tree[f"{st}/Drives/{i}"] = {"Name": f"Disk {i}", "Status": {"Health": "OK"}}

    async def handler(req):
        live[0] += 1
        peak[0] = max(peak[0], live[0])
        await asyncio.sleep(0.005)
        live[0] -= 1
        body = tree.get(req.url.path)
        return httpx.Response(200, json=body) if body is not None else httpx.Response(404)

    r, _ = run_poll(handler)
    assert r["reachable"] and len(r["data"]["disks"]) == 10
    assert peak[0] <= redfish_poller.MAX_CONCURRENT


def test_failed_detail_refresh_keeps_cached_detail_and_poll_succeeds():
    good, _ = run_poll(serve(dell_tree(disk_health="Critical")))
    assert good["reachable"] and len(good["data"]["disks"]) == 2
    expire()
    # iDRAC now times out on every Storage / Manager request, /Systems and Chassis still answer
    r, _ = run_poll(serve(dell_tree(), broken=lambda p: "/Storage" in p or "/Managers" in p))
    assert r["reachable"] and r["error"] is None
    for k in ("disks", "volumes", "controllers", "firmware", "storage_health"):
        assert r["data"][k] == good["data"][k], k  # last good detail, not a half-empty one
    ts, _ = redfish_poller._detail[DEV["id"]]
    # retried sooner than a full DETAIL_SECONDS
    import time
    assert DETAIL_SECONDS - (time.monotonic() - ts) <= redfish_poller.DETAIL_RETRY_SECONDS + 1


def test_partial_detail_refresh_keeps_cached_detail():
    good, _ = run_poll(serve(dell_tree()))
    expire()
    r, _ = run_poll(serve(dell_tree(disk_health="Critical"), broken=lambda p: p.endswith("/Drives/0"),
                          exc=httpx.ConnectError))
    assert r["reachable"] and r["data"]["disks"] == good["data"]["disks"]  # Disk 0 not dropped


def test_detail_refresh_exception_never_fails_poll(monkeypatch):
    good, _ = run_poll(serve(dell_tree()))
    expire()

    async def boom(api, system):
        raise RuntimeError("unexpected iDRAC payload")

    monkeypatch.setattr(redfish_poller, "_details", boom)
    r, _ = run_poll(serve(dell_tree()))
    assert r["reachable"] and r["data"]["disks"] == good["data"]["disks"]


def test_detail_refresh_timeout_without_cache_still_reachable(monkeypatch):
    monkeypatch.setattr(redfish_poller, "DETAIL_BUDGET_SECONDS", 0.05)

    async def slow(api, system):
        await asyncio.sleep(1)

    monkeypatch.setattr(redfish_poller, "_details", slow)
    r, _ = run_poll(serve(dell_tree()))
    assert r["reachable"] and r["data"]["model"] == "PowerEdge R440" and "disks" not in r["data"]


def test_missing_optional_resources_are_not_errors():
    tree = dell_tree()
    del tree["/redfish/v1/Systems/System.Embedded.1/Storage/RAID.SL.3-1/Volumes"]  # 404
    run_poll(serve(tree))
    ts, detail = redfish_poller._detail[DEV["id"]]
    import time
    assert time.monotonic() - ts < 5 and "volumes" not in detail  # complete refresh: full DETAIL_SECONDS cache


def test_systems_failure_is_still_unreachable():
    r, _ = run_poll(serve(dell_tree(), broken=lambda p: p == "/redfish/v1/Systems"))
    assert not r["reachable"] and "ReadTimeout" in r["error"]


# ------------------------------------------------------------------ scheduler
class Buf:
    def __init__(self):
        self.items = []

    def put(self, kind, item):
        self.items.append(item)


def test_sources_reported_separately_and_errors_labelled(monkeypatch):
    async def snmp_ok(dev):
        return {"reachable": True, "error": None, "data": {"cpu_pct": 1}}

    async def redfish_crash(dev):
        raise RuntimeError("bug")

    monkeypatch.setattr(pollers.snmp_poller, "poll", snmp_ok)
    monkeypatch.setattr(pollers.redfish_poller, "poll", redfish_crash)
    buf, stats = Buf(), Counter()
    p = pollers.Pollers(buf, stats)
    asyncio.run(p._poll_device({"id": 1, "name": "x", "snmp": {"community": "c"}, "redfish": {"url": "https://bmc"}}))
    assert [(m["source"], m["reachable"]) for m in buf.items] == [("snmp", True), ("redfish", False)]
    assert "redfish poller error" in buf.items[1]["error"]
    assert stats == Counter({"poll_snmp_ok": 1, "poll_redfish_fail": 1})


def test_slow_redfish_does_not_delay_snmp_or_other_devices(monkeypatch):
    async def body():
        gate = asyncio.Event()

        async def snmp_ok(dev):
            return {"reachable": True, "error": None, "data": {}}

        async def redfish_slow(dev):
            await gate.wait()
            return {"reachable": True, "error": None, "data": {}}

        monkeypatch.setattr(pollers.snmp_poller, "poll", snmp_ok)
        monkeypatch.setattr(pollers.redfish_poller, "poll", redfish_slow)
        buf = Buf()
        p = pollers.Pollers(buf, Counter())
        p.apply_config({"devices": [{"id": 1, "snmp": {"community": "c"}, "redfish": {"url": "https://bmc"}}, {"id": 2, "snmp": {"community": "c"}}],
                        "poll_interval_seconds": 30})
        p._schedule_devices(0.0)
        await asyncio.sleep(0.01)
        # SNMP of the slow device and the other device already reported while Redfish is still running
        assert sorted((m["device_id"], m["source"]) for m in buf.items) == [(1, "snmp"), (2, "snmp")]
        p._schedule_devices(100.0)  # next interval: device 1 still in flight -> not polled again
        await asyncio.sleep(0.01)
        assert [m["device_id"] for m in buf.items].count(1) == 1 and len(buf.items) == 3
        gate.set()
        await asyncio.sleep(0.01)
        assert (1, "redfish") in {(m["device_id"], m["source"]) for m in buf.items}
        assert p._dev_inflight == set()

    asyncio.run(body())
