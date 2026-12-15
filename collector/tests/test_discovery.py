"""Device discovery on the collector, with a fake network (no packets are sent)."""
import asyncio
import json
import time
from collections import Counter

import pytest

from collector.discovery import (DEFAULT_PORTS, MAX_HOSTS, DiscoveryRunner, Net, OuiDb, RateLimiter, Scanner,
                                 expand_subnets, guess_type)


class FakeNet:
    """10.0.0.1: pings, switch with SNMP; .2: no ping but TCP 443 refused (alive); .3: only in ARP; .4: dead."""
    icmp_mode = "dgram"

    def __init__(self):
        self.calls = Counter()
        self.snmp_hosts = []

    async def ping(self, ip, timeout=1.0):
        self.calls["ping"] += 1
        return ip == "10.0.0.1"

    async def tcp(self, ip, port, timeout=0.5):
        self.calls["tcp"] += 1
        if ip == "10.0.0.1" and port in (22, 443):
            return "open"
        if ip == "10.0.0.2" and port == 443:
            return "closed"
        if ip == "10.0.0.2" and port in (9100, 80):
            return "open"
        return None

    def arp_table(self):
        return {"10.0.0.1": "00:00:0C:12:34:56", "10.0.0.3": "02:42:0A:00:00:03", "192.168.9.9": "AA:AA:AA:AA:AA:AA"}

    async def rdns(self, ip, timeout=2.0):
        return {"10.0.0.2": "printer-2f.corp.test"}.get(ip)

    async def snmp(self, ip, community, timeout=1.0):
        self.snmp_hosts.append((ip, community))
        if ip == "10.0.0.1":
            return {"sys_name": "core-sw1", "sys_descr": "Cisco IOS Software, Catalyst 9300 switch",
                    "sys_object_id": "1.3.6.1.4.1.9.1.2494", "model": "C9300-48P", "serial": "FOC1234X0AB"}
        return None


def test_expand_subnets_caps_and_validation():
    hosts, errors = expand_subnets(["10.1.0.0/22", "10.2.0.0/21", "fe80::/64", "nonsense", "127.0.0.0/24",
                                    "10.3.0.5/32", "10.1.0.0/24"])
    assert len(hosts) == 1022 + 1                     # /22 usable hosts + the /32; duplicate /24 ignored
    assert "10.3.0.5" in hosts and "10.1.0.0" not in hosts and "10.1.3.255" not in hosts
    assert any("10.2.0.0/21" in e and "larger than /22" in e for e in errors)
    assert any("IPv4" in e for e in errors) and any("not a valid CIDR" in e for e in errors)
    assert any("127.0.0.0/24" in e for e in errors)
    hosts, errors = expand_subnets([f"10.{i}.0.0/22" for i in range(5)])
    assert len(hosts) == MAX_HOSTS and any("limited" in e for e in errors)


def test_oui_lookup_from_bundled_ieee_data():
    oui = OuiDb()
    assert "cisco" in oui.lookup("00:00:0c:12:34:56").lower()
    assert oui.lookup("02:42:0a:00:00:03").startswith("(locally administered")
    assert oui.lookup(None) is None and oui.lookup("zz") is None


def test_guess_type():
    assert guess_type(None, [], {"sys_object_id": "1.3.6.1.4.1.12356.101.1.1", "sys_descr": "x"})[0] == "firewall"
    assert guess_type(None, [], {"sys_descr": "Cisco IOS Software, C2960 switch"})[0] == "switch"
    assert guess_type(None, [], {"sys_descr": "Linux nas01 4.4 Synology DiskStation"})[0] == "nas"
    assert guess_type(None, [80, 9100], None) == ("printer", "port 9100 (raw printing) open")
    assert guess_type("Ubiquiti Inc", [22, 443], None)[0] == "ap"
    assert guess_type("American Power Conversion Corp", [80], None)[0] == "ups"
    assert guess_type("Yealink(Xiamen) Network Technology Co.,Ltd.", [80], None)[0] == "phone"
    assert guess_type("Intel Corporate", [445, 3389], None)[0] == "pc"
    assert guess_type(None, [22, 443], None)[0] == "server"
    assert guess_type(None, [], None) == ("other", "no distinctive signature")


def test_scan_with_fake_network():
    net = FakeNet()
    scanner = Scanner(net=net, rate=10_000, concurrency=8)
    res = asyncio.run(scanner.scan(["10.0.0.0/29"], ports=[8080], community="s3cret"))
    by_ip = {d["ip"]: d for d in res["devices"]}
    assert list(by_ip) == ["10.0.0.1", "10.0.0.2", "10.0.0.3"] and res["hosts_scanned"] == 6
    sw = by_ip["10.0.0.1"]
    assert sw["alive_via"] == "icmp" and sw["mac"] == "00:00:0C:12:34:56" and "cisco" in sw["vendor"].lower()
    assert sw["open_ports"] == [22, 443] and sw["snmp"]["model"] == "C9300-48P" and sw["guessed_type"] == "switch"
    assert sw["hostname"] == "core-sw1" and sw["snmp_udp_161"] is True  # no rDNS: falls back to sysName
    pr = by_ip["10.0.0.2"]
    assert pr["alive_via"] == "tcp/443" and pr["mac"] is None and pr["vendor"] is None  # routed: IP only
    assert pr["guessed_type"] == "printer" and pr["hostname"] == "printer-2f.corp.test"
    assert by_ip["10.0.0.3"]["alive_via"] == "arp"
    assert "192.168.9.9" not in by_ip  # ARP entries outside the configured subnets are not reported
    # every live host probed on the default + configured ports; SNMP only with the configured community
    assert sorted({c for _, c in net.snmp_hosts}) == ["s3cret"] and len(net.snmp_hosts) == 3
    assert net.calls["tcp"] >= 3 * (len(DEFAULT_PORTS) + 1)


def test_scan_without_community_sends_no_snmp():
    net = FakeNet()
    res = asyncio.run(Scanner(net=net, rate=10_000).scan(["10.0.0.0/30"]))
    assert net.snmp_hosts == [] and all(d["snmp"] is None for d in res["devices"])


def test_rate_limiter_spaces_operations():
    async def body():
        rl = RateLimiter(rate=50)
        t0 = time.monotonic()
        for _ in range(6):
            await rl.wait()
        return time.monotonic() - t0
    assert asyncio.run(body()) >= 0.09  # 5 gaps of 20 ms


def test_arp_table_parsing(tmp_path):
    p = tmp_path / "arp"
    p.write_text("IP address       HW type     Flags       HW address            Mask     Device\n"
                 "10.89.0.11       0x1         0x2         02:42:0a:59:00:0b     *        eth0\n"
                 "10.89.0.99       0x1         0x0         00:00:00:00:00:00     *        eth0\n")
    assert Net(arp_path=str(p)).arp_table() == {"10.89.0.11": "02:42:0A:59:00:0B"}


class Resp:
    def __init__(self, code=200):
        self.status_code, self.text = code, ""


class FakeCentral:
    def __init__(self, codes):
        self.codes, self.posts = list(codes), []

    async def post(self, path, body):
        self.posts.append((path, body))
        code = self.codes.pop(0) if self.codes else 200
        if code == "down":
            raise OSError("connection refused")
        return Resp(code)


def runner(tmp_path, central, clock):
    return DiscoveryRunner(central, str(tmp_path), Counter(), scanner=Scanner(net=FakeNet(), rate=10_000),
                           clock=lambda: clock[0])


def test_runner_schedule_scan_now_and_reporting(tmp_path):
    clock = [1_000_000.0]
    central = FakeCentral(["down", 200])
    r = runner(tmp_path, central, clock)
    r.apply_config({"config_version": 3})  # older central: no discovery section
    assert r.due() is None and r.stats["discovery_enabled"] is False
    cfg = {"discovery": {"enabled": True, "subnets": ["10.0.0.0/30"], "interval_minutes": 60, "ports": [],
                         "snmp_community": None, "scan_request_id": None}}
    r.apply_config(cfg)
    assert r.due() == "schedule"  # never scanned
    res = asyncio.run(r.run_once("schedule"))
    assert len(res["devices"]) == 2 and central.posts[0][0] == "/agent/v1/discovery/results"
    assert r.state["pending"] is not None  # central was down: kept on disk
    assert json.loads((tmp_path / "discovery_state.json").read_text())["pending"]["scan_id"] == res["scan_id"]
    assert r.due() is None
    assert asyncio.run(r.flush()) is True and r.state["pending"] is None
    clock[0] += 3600
    assert r.due() == "schedule"
    cfg["discovery"]["scan_request_id"] = "req-1"
    r.apply_config(cfg)
    asyncio.run(r.run_once(r.due()))
    assert central.posts[-1][1]["reason"] == "scan now" and central.posts[-1][1]["scan_request_id"] == "req-1"
    assert r.due() is None  # request handled; persists across restarts:
    assert runner(tmp_path, central, clock).state["last_request_id"] == "req-1"
    cfg["discovery"]["enabled"] = False
    r.apply_config(cfg)
    cfg["discovery"]["scan_request_id"] = "req-2"
    assert r.due() is None  # disabled: no scans at all


def test_runner_drops_report_when_central_is_old(tmp_path):
    central = FakeCentral([404])
    r = runner(tmp_path, central, [0.0])
    r.apply_config({"discovery": {"enabled": True, "subnets": ["10.0.0.0/30"], "interval_minutes": 0,
                                  "scan_request_id": "x"}})
    asyncio.run(r.run_once("scan now"))
    assert r.state["pending"] is None  # not retried forever


def test_net_snmp_uses_the_shared_snmp_client(monkeypatch):
    """Regression: discovery's SNMP probe goes through snmp_poller.Client (no private helpers)."""
    from collector import snmp_poller
    from collector.discovery import SNMP_OIDS

    seen = {}

    class FakeClient:
        def __init__(self, auth, target):
            seen["community"] = str(auth.communityName)

        async def get(self, oids):
            seen["oids"] = oids
            return {SNMP_OIDS["sys_name"]: "core-sw1", SNMP_OIDS["sys_object_id"]: "1.3.6.1.4.1.9.1.2694"}

    monkeypatch.setattr(snmp_poller, "Client", FakeClient)
    got = asyncio.run(Net().snmp("127.0.0.1", "s3cret"))
    assert got == {"sys_name": "core-sw1", "sys_object_id": "1.3.6.1.4.1.9.1.2694"}
    assert seen["community"] == "s3cret" and set(seen["oids"]) == set(SNMP_OIDS.values())

    class Silent(FakeClient):
        async def get(self, oids):
            raise snmp_poller.sp.SnmpError("No SNMP response received before timeout")

    monkeypatch.setattr(snmp_poller, "Client", Silent)
    assert asyncio.run(Net().snmp("127.0.0.1", "s3cret")) is None
