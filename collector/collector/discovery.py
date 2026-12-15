"""Device auto-discovery on the customer LAN (feeds the central IT asset register).

Per configured subnet (max /22): ICMP ping sweep (unprivileged ICMP socket; raw socket if allowed),
falling back to a light TCP connect check, then for every live host: MAC from the kernel ARP table
(same layer-2 segment only), vendor from the bundled IEEE OUI list, reverse-DNS name, a TCP probe of
common ports, and - only if a community is configured - an SNMP v2c GET of sysName / sysDescr /
sysObjectID / ENTITY-MIB model + serial. Everything is rate-limited. Results go to central over mTLS.

Scans run on the configured interval, or when central sets a new ``scan_request_id`` ("Scan now").
"""
import asyncio
import gzip
import ipaddress
import json
import logging
import os
import random
import socket
import struct
import time
import uuid
from datetime import datetime, timezone

log = logging.getLogger("collector.discovery")

DEFAULT_PORTS = (22, 23, 80, 443, 445, 3389, 9100, 8443)
ALIVE_PORTS = (443, 80, 22)    # quick TCP liveness check for hosts that do not answer ping
MIN_PREFIX = 22                # each subnet capped at /22 (1024 addresses)
MAX_HOSTS = 4096               # per scan, all subnets together
OUI_PATH = os.path.join(os.path.dirname(__file__), "data", "oui.tsv.gz")
SNMP_OIDS = {
    "sys_name": "1.3.6.1.2.1.1.5.0",
    "sys_descr": "1.3.6.1.2.1.1.1.0",
    "sys_object_id": "1.3.6.1.2.1.1.2.0",
    "model": "1.3.6.1.2.1.47.1.1.1.1.13.1",    # ENTITY-MIB entPhysicalModelName.1
    "serial": "1.3.6.1.2.1.47.1.1.1.1.11.1",   # ENTITY-MIB entPhysicalSerialNum.1
}


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


# ------------------------------------------------------------------ OUI vendor lookup (offline)
class OuiDb:
    def __init__(self, path: str = OUI_PATH) -> None:
        self.path = path
        self._db: dict[str, str] | None = None

    def _load(self) -> dict[str, str]:
        if self._db is None:
            db = {}
            try:
                with gzip.open(self.path, "rt", encoding="utf-8") as f:
                    for line in f:
                        if line.startswith("#"):
                            continue
                        prefix, _, org = line.rstrip("\n").partition("\t")
                        db[prefix] = org
            except OSError as exc:
                log.warning("OUI data not available (%s): vendors will be empty", exc)
            self._db = db
        return self._db

    def lookup(self, mac: str | None) -> str | None:
        if not mac:
            return None
        hexes = mac.replace(":", "").replace("-", "").upper()
        if len(hexes) < 6:
            return None
        if int(hexes[0:2], 16) & 0x02:
            return "(locally administered / randomised MAC)"
        return self._load().get(hexes[:6])


# ------------------------------------------------------------------ network primitives (mocked in tests)
def _icmp_checksum(data: bytes) -> int:
    if len(data) % 2:
        data += b"\0"
    s = sum(struct.unpack(f"!{len(data) // 2}H", data))
    s = (s >> 16) + (s & 0xFFFF)
    s += s >> 16
    return ~s & 0xFFFF


class Net:
    """Real network access. Every method is safe to call concurrently."""

    def __init__(self, arp_path: str = "/proc/net/arp") -> None:
        self.arp_path = arp_path
        self.icmp_mode: str | None = None  # "dgram" (unprivileged), "raw", or "none"

    def _icmp_socket(self):
        kinds = [self.icmp_mode] if self.icmp_mode in ("dgram", "raw") else ["dgram", "raw"]
        for kind in kinds:
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM if kind == "dgram" else socket.SOCK_RAW,
                                  socket.IPPROTO_ICMP)
                if self.icmp_mode != kind:
                    log.info("discovery: ICMP via %s socket", kind)
                self.icmp_mode = kind
                return s, kind
            except OSError:
                continue
        if self.icmp_mode != "none":
            log.warning("discovery: ICMP not permitted (net.ipv4.ping_group_range / CAP_NET_RAW); "
                        "using TCP and ARP for liveness only")
        self.icmp_mode = "none"
        return None, "none"

    async def ping(self, ip: str, timeout: float = 1.0) -> bool | None:
        """True = echo reply, False = no reply, None = ICMP unavailable."""
        s, kind = self._icmp_socket()
        if s is None:
            return None
        ident, seq = random.randint(0, 0xFFFF), 1
        payload = b"netwatch-discovery"
        header = struct.pack("!BBHHH", 8, 0, 0, ident, seq)
        pkt = struct.pack("!BBHHH", 8, 0, _icmp_checksum(header + payload), ident, seq) + payload
        loop = asyncio.get_running_loop()
        s.setblocking(False)
        try:
            await loop.sock_sendto(s, pkt, (ip, 0))
            deadline = loop.time() + timeout
            while (remaining := deadline - loop.time()) > 0:
                data, addr = await asyncio.wait_for(loop.sock_recvfrom(s, 2048), remaining)
                if addr[0] != ip:
                    continue
                if kind == "raw":
                    data = data[(data[0] & 0x0F) * 4:]
                    if len(data) >= 8 and data[0] == 0 and struct.unpack("!H", data[4:6])[0] == ident:
                        return True
                elif data and data[0] == 0:  # dgram: the kernel matches the identifier for us
                    return True
            return False
        except (asyncio.TimeoutError, OSError):
            return False
        finally:
            s.close()

    async def tcp(self, ip: str, port: int, timeout: float = 0.5) -> str | None:
        """'open', 'closed' (refused: host is alive) or None (no answer)."""
        try:
            _, w = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout)
        except ConnectionRefusedError:
            return "closed"
        except (asyncio.TimeoutError, OSError):
            return None
        w.close()
        try:
            await asyncio.wait_for(w.wait_closed(), 1)
        except (asyncio.TimeoutError, OSError):
            pass
        return "open"

    def arp_table(self) -> dict[str, str]:
        """IP -> MAC from the kernel neighbour table (complete entries only)."""
        out = {}
        try:
            with open(self.arp_path) as f:
                next(f, None)
                for line in f:
                    p = line.split()
                    if len(p) >= 4 and p[2] == "0x2" and p[3] != "00:00:00:00:00:00":
                        out[p[0]] = p[3].upper()
        except OSError:
            pass
        return out

    async def rdns(self, ip: str, timeout: float = 2.0) -> str | None:
        loop = asyncio.get_running_loop()
        try:
            name = (await asyncio.wait_for(loop.run_in_executor(None, socket.gethostbyaddr, ip), timeout))[0]
        except (asyncio.TimeoutError, OSError):
            return None
        name = name.rstrip(".").lower()
        return None if not name or name == ip else name

    async def snmp(self, ip: str, community: str, timeout: float = 1.0) -> dict | None:
        try:
            from pysnmp.hlapi.v3arch.asyncio import CommunityData, UdpTransportTarget

            from .snmp_poller import Client

            target = await UdpTransportTarget.create((ip, 161), timeout=timeout, retries=0)
            got = await Client(CommunityData(community, mpModel=1), target).get(list(SNMP_OIDS.values()))
        except Exception:  # noqa: BLE001 - SNMP is best effort (timeout, no agent, wrong community)
            return None
        data = {k: got[oid] for k, oid in SNMP_OIDS.items() if oid in got}
        if not data:
            return None
        return {k: (str(v)[:500] if v is not None else None) for k, v in data.items()}


class RateLimiter:
    """At most `rate` operations per second (token bucket, burst 1)."""

    def __init__(self, rate: float) -> None:
        self.interval = 1.0 / rate if rate > 0 else 0
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        if not self.interval:
            return
        async with self._lock:
            loop = asyncio.get_running_loop()
            now = loop.time()
            if self._next > now:
                await asyncio.sleep(self._next - now)
            self._next = max(now, self._next) + self.interval


# ------------------------------------------------------------------ device type guess
def guess_type(vendor: str | None, ports: list[int], snmp: dict | None) -> tuple[str, str]:
    """Best-effort asset type (server, switch, firewall, ap, nas, pc, printer, ups, phone, other) + reason."""
    v = (vendor or "").lower()
    if snmp:
        d = f"{snmp.get('sys_descr') or ''} {snmp.get('model') or ''}".lower()
        oid = snmp.get("sys_object_id") or ""
        rules = [
            ("firewall", ("fortigate", "fortios", "pan-os", "palo alto", "sophos", "sonicwall", "watchguard", "asa ")),
            ("ups", ("ups", "smart-ups", "network management card")),
            ("printer", ("printer", "laserjet", "jetdirect", "officejet", "imagerunner", "mfp")),
            ("nas", ("synology", "diskstation", "qnap", "truenas", "netapp")),
            ("ap", ("access point", "unifi", "airos", "aruba ap", "instant on ap", "ruckus")),
            ("switch", ("switch", "catalyst", "nexus", "procurve", "aruba os-cx", "arubaos-cx", "edgeswitch")),
            ("pc", ("windows 10", "windows 11")),
            ("server", ("windows server", "linux", "vmware esxi", "idrac", "ilo", "xclarity")),
        ]
        if oid.startswith("1.3.6.1.4.1.12356."):
            return "firewall", "SNMP sysObjectID: Fortinet"
        for t, words in rules:
            if any(w in d for w in words):
                return t, f"SNMP sysDescr mentions {next(w for w in words if w in d).strip()!r}"
        if "cisco ios" in d or oid.startswith("1.3.6.1.4.1.9."):
            return "switch", "SNMP: Cisco network device (switch or router)"
    if 9100 in ports:
        return "printer", "port 9100 (raw printing) open"
    vendor_rules = [
        ("firewall", ("fortinet", "palo alto", "sophos", "sonicwall", "watchguard", "check point")),
        ("ups", ("american power conversion", "apc by schneider", "eaton", "vertiv", "liebert", "cyberpower")),
        ("nas", ("synology", "qnap")),
        ("phone", ("yealink", "polycom", "grandstream", "snom", "mitel", "avaya", "fanvil")),
        ("printer", ("brother", "canon", "epson", "kyocera", "ricoh", "xerox", "lexmark", "konica", "sharp corp")),
        ("ap", ("ubiquiti", "ruckus", "cambium", "aruba", "engenius")),
        ("switch", ("cisco", "juniper", "arista", "netgear", "tp-link", "d-link", "zyxel", "mikrotik", "extreme")),
        ("server", ("supermicro", "super micro", "dell", "lenovo", "hewlett packard enterprise", "inspur", "vmware")),
    ]
    for t, words in vendor_rules:
        if any(w in v for w in words):
            return t, f"MAC vendor {vendor}"
    if 3389 in ports:
        return "pc", "RDP (3389) open"
    if 445 in ports:
        return "pc", "SMB (445) open"
    if 22 in ports and (80 in ports or 443 in ports):
        return "server", "SSH and web ports open"
    return "other", "no distinctive signature"


# ------------------------------------------------------------------ scanner
def expand_subnets(subnets: list[str]) -> tuple[list[str], list[str]]:
    """Host addresses to scan + errors. Subnets larger than /22 and non-IPv4 are refused."""
    hosts, errors, seen = [], [], set()
    for cidr in subnets:
        try:
            net = ipaddress.ip_network(str(cidr).strip(), strict=False)
        except ValueError:
            errors.append(f"{cidr}: not a valid CIDR")
            continue
        if net.version != 4:
            errors.append(f"{cidr}: only IPv4 subnets are scanned")
            continue
        if net.prefixlen < MIN_PREFIX:
            errors.append(f"{cidr}: larger than /{MIN_PREFIX} - refused (split it into /{MIN_PREFIX} or smaller)")
            continue
        if net.is_loopback or net.is_multicast or net.is_unspecified or net.is_link_local:
            errors.append(f"{cidr}: not a scannable LAN range")
            continue
        for ip in (net.hosts() if net.prefixlen < 31 else net):
            s = str(ip)
            if s not in seen:
                seen.add(s)
                hosts.append(s)
    if len(hosts) > MAX_HOSTS:
        errors.append(f"scan limited to the first {MAX_HOSTS} addresses")
        hosts = hosts[:MAX_HOSTS]
    return hosts, errors


class Scanner:
    def __init__(self, net=None, oui: OuiDb | None = None, concurrency: int = 32, rate: float = 100.0,
                 ping_timeout: float = 1.0, tcp_timeout: float = 0.5) -> None:
        self.net = net or Net()
        self.oui = oui or OuiDb()
        self.concurrency, self.rate = concurrency, rate
        self.ping_timeout, self.tcp_timeout = ping_timeout, tcp_timeout

    async def scan(self, subnets: list[str], ports: list[int] | None = None, community: str | None = None) -> dict:
        started = utcnow()
        t0 = time.monotonic()
        hosts, errors = expand_subnets(subnets)
        ports = sorted({*DEFAULT_PORTS, *(int(p) for p in ports or [] if 0 < int(p) < 65536)})
        sem, limiter = asyncio.Semaphore(self.concurrency), RateLimiter(self.rate)
        alive: dict[str, str] = {}

        async def probe_alive(ip: str) -> None:
            async with sem:
                await limiter.wait()
                if await self.net.ping(ip, self.ping_timeout):
                    alive[ip] = "icmp"
                    return
                for port in ALIVE_PORTS:
                    await limiter.wait()
                    if await self.net.tcp(ip, port, self.tcp_timeout):
                        alive[ip] = f"tcp/{port}"
                        return

        await asyncio.gather(*(probe_alive(ip) for ip in hosts))
        arp = self.net.arp_table()
        in_scope = set(hosts)
        for ip in arp:
            if ip in in_scope and ip not in alive:
                alive[ip] = "arp"

        async def describe(ip: str) -> dict:
            async with sem:
                open_ports = []
                for port in ports:
                    await limiter.wait()
                    if await self.net.tcp(ip, port, self.tcp_timeout) == "open":
                        open_ports.append(port)
                hostname = await self.net.rdns(ip)
                snmp = None
                if community:
                    await limiter.wait()
                    snmp = await self.net.snmp(ip, community)
            mac = arp.get(ip)
            vendor = self.oui.lookup(mac)
            gtype, reason = guess_type(vendor, open_ports, snmp)
            return {"ip": ip, "mac": mac, "vendor": vendor, "hostname": hostname or (snmp or {}).get("sys_name"),
                    "open_ports": open_ports, "snmp": snmp, "snmp_udp_161": bool(snmp), "guessed_type": gtype,
                    "guess_reason": reason, "alive_via": alive[ip]}

        devices = await asyncio.gather(*(describe(ip) for ip in sorted(alive, key=ipaddress.ip_address)))
        return {"scan_id": uuid.uuid4().hex, "started_at": started, "finished_at": utcnow(),
                "duration_s": round(time.monotonic() - t0, 1), "subnets": list(subnets), "hosts_scanned": len(hosts),
                "icmp": getattr(self.net, "icmp_mode", None), "errors": errors, "devices": list(devices)}


# ------------------------------------------------------------------ scheduling + reporting
class DiscoveryRunner:
    """Runs scans per the central config and reports them; persists state in the data dir."""

    def __init__(self, central, data_dir: str, stats, scanner: Scanner | None = None, clock=time.time,
                 tick: float = 20.0) -> None:
        self.central, self.stats, self.clock, self.tick = central, stats, clock, tick
        self.scanner = scanner or Scanner()
        self.state_path = os.path.join(data_dir, "discovery_state.json")
        self.cfg: dict | None = None
        self.state = self._load()
        self._running = False

    def _load(self) -> dict:
        try:
            with open(self.state_path) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _save(self) -> None:
        tmp = self.state_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.state, f)
        os.replace(tmp, self.state_path)

    def apply_config(self, cfg: dict | None) -> None:
        section = (cfg or {}).get("discovery")  # missing = older central: discovery off
        self.cfg = section if isinstance(section, dict) else None
        self.stats["discovery_enabled"] = bool(self.cfg and self.cfg.get("enabled"))

    def due(self) -> str | None:
        c = self.cfg
        if not c or not c.get("enabled") or not c.get("subnets"):
            return None
        req = c.get("scan_request_id")
        if req and req != self.state.get("last_request_id"):
            return "scan now"
        interval = int(c.get("interval_minutes") or 0)
        if interval > 0 and self.clock() - float(self.state.get("last_scan_ts") or 0) >= interval * 60:
            return "schedule"
        return None

    async def run_once(self, reason: str) -> dict:
        c = self.cfg or {}
        # mark the attempt first: a failing scan must not be retried every tick
        self.state.update(last_scan_ts=self.clock(), last_request_id=c.get("scan_request_id"))
        self._save()
        self._running = True
        log.info("discovery scan (%s): %s", reason, ", ".join(c.get("subnets") or []))
        try:
            result = await self.scanner.scan(c.get("subnets") or [], c.get("ports") or [], c.get("snmp_community"))
        finally:
            self._running = False
        result["reason"] = reason
        result["scan_request_id"] = c.get("scan_request_id")
        self.state["pending"] = result
        self._save()
        self.stats["discovery_last_scan"] = result["finished_at"]
        self.stats["discovery_last_found"] = len(result["devices"])
        log.info("discovery scan done: %d live host(s) of %d in %.1f s%s", len(result["devices"]),
                 result["hosts_scanned"], result["duration_s"], f"; {result['errors']}" if result["errors"] else "")
        await self.flush()
        return result

    async def flush(self) -> bool:
        """Send the last unsent result to central (kept on disk until central accepts it)."""
        pending = self.state.get("pending")
        if not pending:
            return True
        try:
            r = await self.central.post("/agent/v1/discovery/results", pending)
        except Exception as exc:  # noqa: BLE001 - central unreachable: retry on the next tick
            log.warning("discovery: could not report results (%s); will retry", exc)
            return False
        if r.status_code == 404:
            log.warning("discovery: central does not support discovery results yet; dropping the report")
        elif r.status_code >= 400:
            log.warning("discovery: central rejected the report (%s): %s", r.status_code, r.text[:200])
            if r.status_code >= 500:
                return False
        self.state["pending"] = None
        self._save()
        return True

    async def loop(self) -> None:
        while True:
            try:
                await self.flush()
                if (reason := self.due()) and not self._running:
                    await self.run_once(reason)
            except Exception:  # noqa: BLE001 - never let discovery take the collector down
                log.exception("discovery cycle failed")
            await asyncio.sleep(self.tick)

