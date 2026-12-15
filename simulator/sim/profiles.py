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
    m.set("1.3.6.1.4.1.9.9.109.1.1.1.1.6.1", lambda: v2c.Gauge32(st.cpu()))   # cpmCPUTotal5secRev
    m.set("1.3.6.1.4.1.9.9.109.1.1.1.1.7.1", lambda: v2c.Gauge32(st.cpu()))   # cpmCPUTotal1minRev
    m.set("1.3.6.1.4.1.9.9.48.1.1.1.2.1", v2c.OctetString("Processor"))       # ciscoMemoryPoolName
    m.set("1.3.6.1.4.1.9.9.48.1.1.1.5.1", lambda: v2c.Gauge32(int(180e6 + random.uniform(-5e6, 5e6))))
    m.set("1.3.6.1.4.1.9.9.48.1.1.1.6.1", lambda: v2c.Gauge32(int(330e6)))
    # CISCO-ENVMON-MIB: temperature, fans, power supplies
    env = "1.3.6.1.4.1.9.9.13.1"
    m.set(f"{env}.3.1.2.1", v2c.OctetString("Inlet Temp Sensor"))
    m.set(f"{env}.3.1.3.1", lambda: v2c.Gauge32(st.temp()))
    m.set(f"{env}.3.1.6.1", v2c.Integer(1))
    for i in (1, 2, 3):
        m.set(f"{env}.4.1.2.{i}", v2c.OctetString(f"Switch 1 - FAN {i}"))
        m.set(f"{env}.4.1.3.{i}", v2c.Integer(1))
    for i in (1, 2):
        m.set(f"{env}.5.1.2.{i}", v2c.OctetString(f"Switch 1 - Power Supply {'AB'[i - 1]}"))
        m.set(f"{env}.5.1.3.{i}", (lambda i=i: v2c.Integer(3 if i == 2 and st.psu_failed else 1)))
    # ENTITY-MIB chassis: class, name, software rev, serial, model
    ent = "1.3.6.1.2.1.47.1.1.1.1"
    m.set(f"{ent}.5.1", v2c.Integer(3))
    m.set(f"{ent}.7.1", v2c.OctetString("Switch 1"))
    m.set(f"{ent}.10.1", v2c.OctetString("17.9.4a"))
    m.set(f"{ent}.11.1", v2c.OctetString("FOC2" + str(st.stable_id() % 10**7).zfill(7)))
    m.set(f"{ent}.13.1", v2c.OctetString(model.split(" ")[-1] if st.profile == "cisco_switch" else model))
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
    m.set("1.3.6.1.2.1.1.2.0", v2c.ObjectIdentifier("1.3.6.1.4.1.12356.101.1.2005"))
    m.set("1.3.6.1.4.1.12356.100.1.1.1.0", v2c.OctetString("FG200FT921000123"))   # fnSysSerial
    m.set("1.3.6.1.4.1.12356.101.4.1.1.0", v2c.OctetString("v7.4.5,build2702,240930 (GA.M)"))  # fgSysVersion
    m.set("1.3.6.1.4.1.12356.101.4.1.5.0", v2c.Gauge32(8 * 1024 * 1024))       # fgSysMemCapacity (KB)
    m.set("1.3.6.1.4.1.12356.101.4.1.6.0", v2c.Gauge32(18400))                 # fgSysDiskUsage (MB)
    m.set("1.3.6.1.4.1.12356.101.4.1.7.0", v2c.Gauge32(122000))                # fgSysDiskCapacity (MB)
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
    hw = "1.3.6.1.4.1.12356.101.4.3.2.1"   # fgHwSensorTable: name / value / alarm
    sensors = [("CPU ON-DIE Temp", lambda: str(st.temp())), ("DTS CPU0", lambda: str(st.temp() + 4)),
               ("FAN1", lambda: "5400"), ("FAN2", lambda: "5520"), ("PS1 Status", lambda: "1"),
               ("PS2 Status", lambda: "1"), ("+12V", lambda: "12.08")]
    for i, (name, fn) in enumerate(sensors, 1):
        m.set(f"{hw}.2.{i}", v2c.OctetString(name))
        m.set(f"{hw}.3.{i}", (lambda fn=fn: v2c.OctetString(fn())))
        m.set(f"{hw}.4.{i}", v2c.Integer(0))
    ha = "1.3.6.1.4.1.12356.101.13.2.1.1"  # fgHaStatsTable: serial / hostname / sync status
    for i, (serial, host) in enumerate((("FG200FT921000123", "FGT-A"), ("FG200FT921000456", "FGT-B")), 1):
        m.set(f"{ha}.2.{i}", v2c.OctetString(serial))
        m.set(f"{ha}.11.{i}", v2c.OctetString(host))
        m.set(f"{ha}.12.{i}", v2c.Integer(1))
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


# ---------------------------------------------------------------- Dell iDRAC SNMP (IDRAC-MIB-SMIv2)
def idrac_mib(st: DeviceState, model: str) -> Mib:
    m = Mib()
    b = "1.3.6.1.4.1.674.10892.5"
    ok, crit = 3, 5  # ObjectStatusEnum ok / critical
    m.set("1.3.6.1.2.1.1.1.0", v2c.OctetString("Linux idrac 5.10.120-yocto-standard (iDRAC9)"))
    m.set("1.3.6.1.2.1.1.2.0", v2c.ObjectIdentifier(b))
    m.set("1.3.6.1.2.1.1.3.0", lambda: v2c.TimeTicks(st.uptime_ticks()))
    m.set("1.3.6.1.2.1.1.5.0", v2c.OctetString(st.name))
    m.set("1.3.6.1.2.1.2.1.0", v2c.Integer(2))
    for i in (1, 2):
        m.set(f"1.3.6.1.2.1.2.2.1.2.{i}", v2c.OctetString(f"NIC.Embedded.{i}-1-1"))
        m.set(f"1.3.6.1.2.1.2.2.1.8.{i}", v2c.Integer(1))
    m.set(f"{b}.1.1.8.0", v2c.OctetString("7.00.30.00"))                       # racFirmwareVersion
    m.set(f"{b}.1.3.2.0", v2c.OctetString(service_tag(st)))                     # systemServiceTag
    m.set(f"{b}.1.3.12.0", v2c.OctetString(model))                              # systemModelName
    m.set(f"{b}.2.1.0", lambda: v2c.Integer(crit if st.psu_failed or st.disk_failed else ok))  # globalSystemStatus
    m.set(f"{b}.2.3.0", lambda: v2c.Integer(crit if st.disk_failed else ok))   # globalStorageStatus
    m.set(f"{b}.2.4.0", v2c.Integer(4))                                         # systemPowerState: on
    for i in (1, 2):                                                            # powerSupplyTable
        m.set(f"{b}.4.600.12.1.5.1.{i}", (lambda i=i: v2c.Integer(crit if i == 2 and st.psu_failed else ok)))
        m.set(f"{b}.4.600.12.1.8.1.{i}", v2c.OctetString(f"PS{i} Status"))
    for i in range(1, 7):                                                       # coolingDeviceTable
        m.set(f"{b}.4.700.12.1.5.1.{i}", v2c.Integer(ok))
        m.set(f"{b}.4.700.12.1.6.1.{i}", (lambda i=i: v2c.Integer(int(6800 + 120 * i + random.uniform(-150, 150)
                                                                        + (1800 if st.psu_failed else 0)))))
        m.set(f"{b}.4.700.12.1.8.1.{i}", v2c.OctetString(f"System Board Fan{i}"))
    for i, (name, off) in enumerate((("System Board Inlet Temp", -14), ("System Board Exhaust Temp", 2),
                                     ("CPU1 Temp", 12), ("CPU2 Temp", 10)), 1):  # temperatureProbeTable (0.1 C)
        m.set(f"{b}.4.700.20.1.5.1.{i}", v2c.Integer(ok))
        m.set(f"{b}.4.700.20.1.6.1.{i}", (lambda off=off: v2c.Integer((st.temp() + off) * 10)))
        m.set(f"{b}.4.700.20.1.8.1.{i}", v2c.OctetString(name))
    for i, (name, mv) in enumerate((("CPU1 VCORE PG", 0), ("System Board 3.3V PG", 0), ("PS1 Voltage 1", 230000),
                                    ("PS2 Voltage 2", 230000)), 1):              # voltageProbeTable (mV)
        m.set(f"{b}.4.600.20.1.5.1.{i}", (lambda i=i: v2c.Integer(crit if i == 4 and st.psu_failed else ok)))
        m.set(f"{b}.4.600.20.1.6.1.{i}", (lambda i=i, mv=mv: v2c.Integer(0 if i == 4 and st.psu_failed else mv)))
        m.set(f"{b}.4.600.20.1.8.1.{i}", v2c.OctetString(name))
    for i in range(1, 9):                                                       # memoryDeviceTable
        m.set(f"{b}.4.1100.50.1.5.1.{i}", v2c.Integer(ok))
        m.set(f"{b}.4.1100.50.1.8.1.{i}", v2c.OctetString(f"DIMM.Socket.{'AB'[(i - 1) // 4]}{(i - 1) % 4 + 1}"))
    for i in (1, 2):                                                            # processorDeviceTable
        m.set(f"{b}.4.1100.30.1.5.1.{i}", v2c.Integer(ok))
    s = f"{b}.5.1.20"
    m.set(f"{s}.130.1.1.2.1", v2c.OctetString("PERC H755 Front"))              # controllerName
    m.set(f"{s}.130.1.1.38.1", lambda: v2c.Integer(crit if st.disk_failed else ok))  # controllerComponentStatus
    for i in range(1, 5):                                                       # physicalDiskTable
        failed = (lambda i=i: i == 3 and st.disk_failed)
        m.set(f"{s}.130.4.1.2.{i}", v2c.OctetString(f"Physical Disk 0:1:{i - 1}"))
        m.set(f"{s}.130.4.1.4.{i}", (lambda f=failed: v2c.Integer(7 if f() else 3)))   # failed / online
        m.set(f"{s}.130.4.1.6.{i}", v2c.OctetString("MZ7LH960HBJR0D3"))
        m.set(f"{s}.130.4.1.7.{i}", v2c.OctetString(f"S4{i}NNA0R{st.stable_id() % 10**5:05d}"))
        m.set(f"{s}.130.4.1.11.{i}", v2c.Integer(915715))
        m.set(f"{s}.130.4.1.24.{i}", (lambda f=failed: v2c.Integer(crit if f() else ok)))
    m.set(f"{s}.140.1.1.2.1", v2c.OctetString("Virtual Disk 0"))               # virtualDiskTable
    m.set(f"{s}.140.1.1.4.1", lambda: v2c.Integer(4 if st.disk_failed else 2))  # degraded / online
    m.set(f"{s}.140.1.1.6.1", v2c.Integer(1830912))
    m.set(f"{s}.140.1.1.13.1", v2c.Integer(6))                                  # RAID 10
    return m


def service_tag(st: DeviceState) -> str:
    return "".join("BCDFGHJKLMNPQRSTVWXYZ0123456789"[(st.stable_id() >> (4 * i)) % 31] for i in range(7))


# ---------------------------------------------------------------- APC Smart-UPS (PowerNet-MIB + UPS-MIB)
def apc_mib(st: DeviceState, model: str) -> Mib:
    m = Mib()
    b = "1.3.6.1.4.1.318.1.1.1"

    def charge() -> int:
        if not st.on_battery:
            return 100
        return max(5, int(100 - (time.time() - st.battery_started) / 6))  # -10 % per minute

    def runtime_min() -> int:
        return int(charge() * (0.42 if st.on_battery else 0.45))

    m.set("1.3.6.1.2.1.1.1.0", v2c.OctetString(f"APC Web/SNMP Management Card (MB:v4.1.0 PF:v6.9.6 PN:apc_hw05_aos_696.bin AF1:v6.9.6 AN1:apc_hw05_sumx_696.bin MN:AP9641 HR:05 SN: ZA1952012345 MD:11/01/2023) (Embedded PowerNet SNMP Agent SW v2.2 compatible)"))
    m.set("1.3.6.1.2.1.1.2.0", v2c.ObjectIdentifier("1.3.6.1.4.1.318.1.3.27"))
    m.set("1.3.6.1.2.1.1.3.0", lambda: v2c.TimeTicks(st.uptime_ticks()))
    m.set("1.3.6.1.2.1.1.5.0", v2c.OctetString(st.name))
    m.set("1.3.6.1.2.1.2.1.0", v2c.Integer(1))
    m.set("1.3.6.1.2.1.2.2.1.2.1", v2c.OctetString("eth0"))
    m.set("1.3.6.1.2.1.2.2.1.8.1", v2c.Integer(1))
    m.set(f"{b}.1.1.1.0", v2c.OctetString(model))                                  # upsBasicIdentModel
    m.set(f"{b}.1.2.1.0", v2c.OctetString("UPS 15.5 (ID18)"))                      # upsAdvIdentFirmwareRevision
    m.set(f"{b}.1.2.3.0", v2c.OctetString("AS2011234567"))                         # upsAdvIdentSerialNumber
    m.set(f"{b}.2.1.1.0", lambda: v2c.Integer(3 if charge() < 25 else 2))         # upsBasicBatteryStatus
    m.set(f"{b}.2.2.1.0", lambda: v2c.Gauge32(charge()))                           # upsAdvBatteryCapacity
    m.set(f"{b}.2.2.2.0", lambda: v2c.Gauge32(27))                                 # upsAdvBatteryTemperature
    m.set(f"{b}.2.2.3.0", lambda: v2c.TimeTicks(runtime_min() * 6000))             # upsAdvBatteryRunTimeRemaining
    m.set(f"{b}.2.2.4.0", v2c.Integer(1))                                          # upsAdvBatteryReplaceIndicator
    m.set(f"{b}.3.2.1.0", lambda: v2c.Gauge32(0 if st.on_battery else int(229 + random.uniform(-2, 2))))
    m.set(f"{b}.4.1.1.0", lambda: v2c.Integer(3 if st.on_battery else 2))         # upsBasicOutputStatus
    m.set(f"{b}.4.2.1.0", lambda: v2c.Gauge32(230))                                # upsAdvOutputVoltage
    m.set(f"{b}.4.2.3.0", lambda: v2c.Gauge32(int(38 + random.uniform(-3, 3))))    # upsAdvOutputLoad
    # standard UPS-MIB (RFC 1628) as the NMC also exposes it
    u = "1.3.6.1.2.1.33.1"
    m.set(f"{u}.1.1.0", v2c.OctetString("APC"))
    m.set(f"{u}.1.2.0", v2c.OctetString(model))
    m.set(f"{u}.2.1.0", lambda: v2c.Integer(3 if charge() < 25 else 2))
    m.set(f"{u}.2.3.0", lambda: v2c.Integer(runtime_min()))
    m.set(f"{u}.2.4.0", lambda: v2c.Integer(charge()))
    m.set(f"{u}.4.1.0", lambda: v2c.Integer(5 if st.on_battery else 3))
    return m


def ups_chatter(st: DeviceState) -> str:
    return f"{pri(6, 1)}{bsd_ts()} {st.name} UPS: Self-test passed." if random.random() < .5 else \
        f"{pri(6, 1)}{bsd_ts()} {st.name} System: Network service started. System IP is 10.89.0.15."


async def ups_fault(st: DeviceState, send, sleep) -> None:
    st.on_battery, st.battery_started = True, time.time()
    send(f"{pri(2, 1)}{bsd_ts()} {st.name} UPS: On battery power in response to an input power problem.")
    await sleep(90)
    st.on_battery = False
    send(f"{pri(5, 1)}{bsd_ts()} {st.name} UPS: No longer on battery power.")


PROFILES = {
    "cisco_switch": {"mib": cisco_mib, "chatter": cisco_chatter, "fault": cisco_fault, "redfish": False},
    "cisco_router": {"mib": cisco_mib, "chatter": cisco_chatter, "fault": cisco_fault, "redfish": False},
    "fortigate": {"mib": forti_mib, "chatter": forti_chatter, "fault": forti_fault, "redfish": False},
    "idrac": {"mib": idrac_mib, "chatter": bmc_chatter, "fault": bmc_fault, "redfish": True},
    "ilo": {"mib": None, "chatter": bmc_chatter, "fault": bmc_fault, "redfish": True},
    "xcc": {"mib": None, "chatter": bmc_chatter, "fault": bmc_fault, "redfish": True},
    "apc_ups": {"mib": apc_mib, "chatter": ups_chatter, "fault": ups_fault, "redfish": False},
}
