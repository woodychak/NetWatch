"""Per-vendor behaviour: SNMP MIB contents, background syslog chatter and injected faults."""
import random
import time
from datetime import datetime, timezone

from pysnmp.proto.api import v2c

from .snmp_agent import Mib
from .state import DeviceState

LOCAL7 = 23
USERS = ["admin", "netops", "jlee", "mchan", "backup-svc"]
MGMT_IPS = ["10.20.1.15", "10.20.1.22", "10.20.4.8", "192.0.2.44"]


def pri(sev: int, fac: int = LOCAL7) -> str:
    return f"<{fac * 8 + sev}>"


def bsd_ts() -> str:
    n = datetime.now(timezone.utc)
    return n.strftime("%b ") + f"{n.day:>2}" + n.strftime(" %H:%M:%S")


# ---------------------------------------------------------------- Cisco IOS
def cisco_line(st: DeviceState, sev: int, mnemonic: str, text: str) -> str:
    n = datetime.now(timezone.utc)
    ts = n.strftime("%b ") + f"{n.day:>2}" + n.strftime(" %H:%M:%S.") + f"{n.microsecond // 1000:03d}"
    return f"{pri(sev)}{st.next_seq()}: {st.name}: *{ts}: %{mnemonic}: {text}"


def cisco_ifname(st: DeviceState, i: int) -> str:
    return f"GigabitEthernet1/0/{i}" if st.profile == "cisco_switch" else f"GigabitEthernet0/0/{i - 1}"


def cisco_chatter(st: DeviceState) -> str:
    r = random.random()
    if r < 0.3:
        return cisco_line(st, 5, "SEC_LOGIN-5-LOGIN_SUCCESS",
                          f"Login Success [user: {random.choice(USERS)}] [Source: {random.choice(MGMT_IPS)}] "
                          f"[localport: 22] at {datetime.now(timezone.utc):%H:%M:%S UTC}")
    if r < 0.4:
        return cisco_line(st, 4, "SEC_LOGIN-4-LOGIN_FAILED",
                          f"Login failed [user: root] [Source: 198.51.100.{random.randint(2, 250)}] "
                          "[localport: 22] [Reason: Login Authentication Failed]")
    if r < 0.55:
        return cisco_line(st, 5, "SYS-5-CONFIG_I",
                          f"Configured from console by {random.choice(USERS)} on vty0 ({random.choice(MGMT_IPS)})")
    if r < 0.75 and st.profile == "cisco_router":
        return cisco_line(st, 6, "BGP-6-ADJCHANGE" if random.random() < .5 else "SYS-6-LOGGINGHOST_STARTSTOP",
                          "Logging to host 10.89.0.3 port 5514 started - CLI initiated")
    if r < 0.85:
        return cisco_line(st, 6, "SSH-5-SSH2_SESSION",
                          f"SSH2 Session request from {random.choice(MGMT_IPS)} (tty = 0) using crypto cipher "
                          "'aes256-ctr', hmac 'hmac-sha2-256' Succeeded")
    return cisco_line(st, 6, "DOT1X-5-SUCCESS",
                      f"Authentication successful for client (0050.56{random.randint(10, 99)}.{random.randint(1000, 9999)}) "
                      f"on Interface Gi1/0/{random.randint(1, 24)}")


async def cisco_fault(st: DeviceState, send, sleep) -> None:
    if st.profile == "cisco_switch":
        i = random.choice([5, 7, 12])
        name = cisco_ifname(st, i)
        st.if_down.add(i)
        send(cisco_line(st, 3, "LINK-3-UPDOWN", f"Interface {name}, changed state to down"))
        send(cisco_line(st, 5, "LINEPROTO-5-UPDOWN", f"Line protocol on Interface {name}, changed state to down"))
        await sleep(75)
        st.if_down.discard(i)
        send(cisco_line(st, 3, "LINK-3-UPDOWN", f"Interface {name}, changed state to up"))
        send(cisco_line(st, 5, "LINEPROTO-5-UPDOWN", f"Line protocol on Interface {name}, changed state to up"))
    else:
        send(cisco_line(st, 5, "OSPF-5-ADJCHG", "Process 1, Nbr 10.255.0.2 on GigabitEthernet0/0/1 from FULL to "
                                                 "DOWN, Neighbor Down: Dead timer expired"))
        send(cisco_line(st, 3, "BGP-3-NOTIFICATION", "sent to neighbor 203.0.113.1 4/0 (hold time expired) 0 bytes"))
        st.if_down.add(2)
        await sleep(60)
        st.if_down.discard(2)
        send(cisco_line(st, 5, "OSPF-5-ADJCHG", "Process 1, Nbr 10.255.0.2 on GigabitEthernet0/0/1 from LOADING "
                                                 "to FULL, Loading Done"))
        send(cisco_line(st, 5, "BGP-5-ADJCHANGE", "neighbor 203.0.113.1 Up"))


def cisco_mib(st: DeviceState, model: str) -> Mib:
    m = Mib()
    n_if = 24 if st.profile == "cisco_switch" else 4
    m.set("1.3.6.1.2.1.1.1.0", v2c.OctetString(f"Cisco IOS Software, {model}, Version 17.9.4a, RELEASE SOFTWARE"))
    m.set("1.3.6.1.2.1.1.2.0", v2c.ObjectIdentifier("1.3.6.1.4.1.9.1.2694"))
    m.set("1.3.6.1.2.1.1.3.0", lambda: v2c.TimeTicks(st.uptime_ticks()))
    m.set("1.3.6.1.2.1.1.5.0", v2c.OctetString(st.name))
    m.set("1.3.6.1.2.1.1.6.0", v2c.OctetString("Simulated rack A01"))
    m.set("1.3.6.1.2.1.2.1.0", v2c.Integer(n_if))
    for i in range(1, n_if + 1):
        m.set(f"1.3.6.1.2.1.2.2.1.1.{i}", v2c.Integer(i))
        m.set(f"1.3.6.1.2.1.2.2.1.2.{i}", v2c.OctetString(cisco_ifname(st, i)))
        # ports 21-24 unused on the switch
        admin_down = st.profile == "cisco_switch" and i > 20
        m.set(f"1.3.6.1.2.1.2.2.1.7.{i}", v2c.Integer(2 if admin_down else 1))
        m.set(f"1.3.6.1.2.1.2.2.1.8.{i}",
              (lambda i=i, ad=admin_down: v2c.Integer(2 if ad or i in st.if_down else 1)))
    m.set("1.3.6.1.4.1.9.9.109.1.1.1.1.6.1", lambda: v2c.Gauge32(st.cpu()))
    m.set("1.3.6.1.4.1.9.9.48.1.1.1.5.1", lambda: v2c.Gauge32(int(180e6 + random.uniform(-5e6, 5e6))))
    m.set("1.3.6.1.4.1.9.9.48.1.1.1.6.1", lambda: v2c.Gauge32(int(330e6)))
    m.set("1.3.6.1.4.1.9.9.13.1.3.1.3.1", lambda: v2c.Gauge32(st.temp()))
    return m


# ---------------------------------------------------------------- FortiGate
def forti_line(st: DeviceState, level: str, sev: int, logid: str, typ: str, sub: str, **kv) -> str:
    n = datetime.now(timezone.utc)
    head = (f'date={n:%Y-%m-%d} time={n:%H:%M:%S} devname="{st.name}" devid="FG200FT92100{st.seq % 1000:03d}" '
            f'eventtime={int(time.time() * 1e9)} tz="+0000" logid="{logid}" type="{typ}" subtype="{sub}" '
            f'level="{level}" vd="root"')
    st.next_seq()
    return pri(sev) + head + "".join(f' {k}="{v}"' if isinstance(v, str) else f" {k}={v}" for k, v in kv.items())


def forti_chatter(st: DeviceState) -> str:
    r = random.random()
    if r < 0.55:
        return forti_line(st, "notice", 5, "0000000013", "traffic", "forward",
                          srcip=f"10.10.{random.randint(1, 9)}.{random.randint(2, 250)}",
                          srcport=random.randint(30000, 65000),
                          dstip=random.choice(["203.0.113.10", "198.51.100.25", "192.0.2.80"]),
                          dstport=random.choice([443, 80, 53, 123]), proto=6,
                          action=random.choice(["accept", "accept", "accept", "deny"]), policyid=random.randint(1, 40),
                          service=random.choice(["HTTPS", "HTTP", "DNS", "NTP"]), sentbyte=random.randint(200, 90000),
                          rcvdbyte=random.randint(200, 900000))
    if r < 0.7:
        return forti_line(st, "information", 6, "0100032001", "event", "system", logdesc="Admin login successful",
                          user=random.choice(USERS), ui=f"https({random.choice(MGMT_IPS)})", action="login",
                          status="success", msg="Administrator logged in successfully")
    if r < 0.8:
        return forti_line(st, "alert", 1, "0419016384", "utm", "ips", logdesc="IPS signature detected",
                          srcip=f"198.51.100.{random.randint(2, 250)}", dstip="10.10.1.20", action="dropped",
                          attack="HTTP.URI.SQL.Injection", msg="web_misc: HTTP.URI.SQL.Injection")
    if r < 0.9:
        return forti_line(st, "notice", 5, "0101037138", "event", "vpn", logdesc="IPsec connection status changed",
                          remip="203.0.113.77", tunnel="to-branch-kln", action="tunnel-up", msg="IPsec tunnel up")
    return forti_line(st, "information", 6, "0100026001", "event", "system", logdesc="DHCP Ack log",
                      msg=f"DHCP server sends a DHCPACK to 10.10.5.{random.randint(2, 250)}")


async def forti_fault(st: DeviceState, send, sleep) -> None:
    old, new = st.ha_primary, ("FGT-B" if st.ha_primary == "FGT-A" else "FGT-A")
    st.ha_primary = new
    st.cpu_spike_until = time.time() + 90
    send(forti_line(st, "critical", 2, "0108037893", "event", "ha", logdesc="HA failover",
                    msg=f"HA failover: member {new} became primary, {old} is now secondary (reason: monitored "
                        f"interface port2 link down)"))
    send(forti_line(st, "warning", 4, "0108037904", "event", "ha", logdesc="HA monitored interface failure",
                    msg="Monitored interface port2 failed on " + old))


def forti_mib(st: DeviceState, model: str) -> Mib:
    m = Mib()
    m.set("1.3.6.1.2.1.1.1.0", v2c.OctetString(f"FortiGate {model} v7.4.5,build2702"))
    m.set("1.3.6.1.2.1.1.3.0", lambda: v2c.TimeTicks(st.uptime_ticks()))
    m.set("1.3.6.1.2.1.1.5.0", v2c.OctetString(st.name))
    m.set("1.3.6.1.2.1.2.1.0", v2c.Integer(8))
    for i in range(1, 9):
        m.set(f"1.3.6.1.2.1.2.2.1.2.{i}", v2c.OctetString(f"port{i}"))
        m.set(f"1.3.6.1.2.1.2.2.1.8.{i}", (lambda i=i: v2c.Integer(2 if i > 6 or i in st.if_down else 1)))
    m.set("1.3.6.1.4.1.12356.101.4.1.3.0", lambda: v2c.Gauge32(st.cpu()))
    m.set("1.3.6.1.4.1.12356.101.4.1.4.0", lambda: v2c.Gauge32(int(42 + random.uniform(-3, 3))))
    m.set("1.3.6.1.4.1.12356.101.4.1.8.0", lambda: v2c.Gauge32(int(18000 + random.uniform(-2500, 2500))))
    m.set("1.3.6.1.4.1.12356.101.13.1.1.0", v2c.Integer(3))
    m.set("1.3.6.1.4.1.12356.101.4.3.2.1.3.1", lambda: v2c.OctetString(str(st.temp())))
    return m


# ---------------------------------------------------------------- servers (BMC)
BMC = {
    "idrac": {"app": "iDRAC", "vendor": "Dell Inc."},
    "ilo": {"app": "iLO5", "vendor": "HPE"},
    "xcc": {"app": "XCC", "vendor": "Lenovo"},
}


def bmc_line(st: DeviceState, sev: int, text: str, msgid: str = "-") -> str:
    if st.profile == "idrac":  # iDRAC9 sends RFC 5424
        ts = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        return f"{pri(sev, 1)}1 {ts} {st.name} iDRAC - {msgid} - {text}"
    return f"{pri(sev, 1)}{bsd_ts()} {st.name} {BMC[st.profile]['app']}: {text}"


def bmc_chatter(st: DeviceState) -> str:
    r = random.random()
    if r < 0.35:
        return bmc_line(st, 6, f"USR0030: Successfully logged in using {random.choice(['root', 'admin'])}, from "
                               f"{random.choice(MGMT_IPS)} and REDFISH.", "USR0030")
    if r < 0.55:
        return bmc_line(st, 6, "USR0032: The session for root from 10.20.1.15 using REDFISH is logged off.", "USR0032")
    if r < 0.7:
        return bmc_line(st, 5, f"TMP0120: The system inlet temperature is {st.temp() - 12} C, within normal range.",
                        "TMP0120")
    if r < 0.85:
        return bmc_line(st, 4, f"FAN0001: Fan {random.randint(1, 6)} RPM is outside of normal operating range "
                               "(transient).", "FAN0001")
    return bmc_line(st, 6, "LOG007: The previous log entry was repeated 1 times.", "LOG007")


async def bmc_fault(st: DeviceState, send, sleep) -> None:
    st.psu_failed = True
    send(bmc_line(st, 2, "PSU0003: PSU failure: Power supply 2 lost input power (AC lost). Redundancy degraded.",
                  "PSU0003"))
    send(bmc_line(st, 3, "PWR1006: The system power supply redundancy is lost.", "PWR1006"))
    await sleep(120)
    st.psu_failed = False
    send(bmc_line(st, 5, "PSU0001: Power supply 2 is operating normally. Redundancy restored.", "PSU0001"))


PROFILES = {
    "cisco_switch": {"mib": cisco_mib, "chatter": cisco_chatter, "fault": cisco_fault, "redfish": False},
    "cisco_router": {"mib": cisco_mib, "chatter": cisco_chatter, "fault": cisco_fault, "redfish": False},
    "fortigate": {"mib": forti_mib, "chatter": forti_chatter, "fault": forti_fault, "redfish": False},
    "idrac": {"mib": None, "chatter": bmc_chatter, "fault": bmc_fault, "redfish": True},
    "ilo": {"mib": None, "chatter": bmc_chatter, "fault": bmc_fault, "redfish": True},
    "xcc": {"mib": None, "chatter": bmc_chatter, "fault": bmc_fault, "redfish": True},
}
