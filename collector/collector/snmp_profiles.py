"""Vendor SNMP profiles: which OIDs to read for a device and how to turn them into NetWatch's normalised
metrics model.

A profile is a list of modules. A module names scalar OIDs (one GET) and tables (walked column by column)
and has a ``parse`` function that maps the raw values to normalised keys::

    health / power_state / model / serial / service_tag / firmware
    cpu_pct, mem_pct, mem_total_bytes, storage[]          (CPU / memory / file systems)
    temperatures[], fans[], psus[], voltages[], sensors[] (environment)
    disks[], volumes[], controllers[], dimms[], cpus[]    (server hardware, RAID)
    ups{}, supplies[], printer_status                     (UPS / printers)
    sessions, ha_mode, ha_members[]                       (firewalls)

Every component is ``{"name": ..., "health": "OK" | "Warning" | "Critical" | "Unknown", ...readings}``.
Central derives the device status and component alerts from these keys only, so a new vendor needs no
central change.

Only OIDs from the published MIB definitions are used (named next to each OID). Values the agent does not
implement simply produce no key. Nothing here touches the network: ``collect`` takes a client with
``get``/``walk`` so the tests drive it with a fake MIB.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

OK, WARN, CRIT, UNKNOWN = "OK", "Warning", "Critical", "Unknown"
_RANK = {None: 0, UNKNOWN: 0, OK: 1, WARN: 2, CRIT: 3}
MAX_ITEMS = 64


def worst(*healths: str | None) -> str | None:
    best = None
    for h in healths:
        if h is not None and (best is None or _RANK.get(h, 0) > _RANK.get(best, 0)):
            best = h
    return best


def worst_of(items: list[dict] | None) -> str | None:
    return worst(*(i.get("health") for i in items or []))


# ------------------------------------------------------------------ value helpers
def num(v: Any) -> float | int | None:
    """Numbers, also from strings such as "45 C/113 F", "1.8 %", "-12"."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v
    m = re.search(r"-?\d+(?:\.\d+)?", str(v))
    if not m:
        return None
    f = float(m.group())
    return int(f) if f.is_integer() else f


def text(v: Any) -> str | None:
    if v is None:
        return None
    s = str(v).strip().strip("\x00").strip()
    return s or None


_UNITS = {"B": 1, "KB": 1024, "MB": 1024 ** 2, "GB": 1024 ** 3, "TB": 1024 ** 4}


def size_bytes(v: Any) -> int | None:
    """"3.9 GB" / "512 MB" -> bytes."""
    s = text(v)
    if not s:
        return None
    m = re.match(r"\s*(-?\d+(?:\.\d+)?)\s*([KMGT]?B)?", s, re.I)
    if not m:
        return None
    return int(float(m.group(1)) * _UNITS.get((m.group(2) or "B").upper(), 1))


def pct(used: Any, total: Any) -> float | None:
    u, t = num(used), num(total)
    if u is None or not t or t <= 0:
        return None
    return round(100.0 * u / t, 1)


def health_text(v: Any) -> str | None:
    """Free-text health ("Normal", "Warning", "Critical", "GOOD") -> normalised health."""
    s = (text(v) or "").lower()
    if not s or s in ("--", "n/a", "unknown", "notpresent", "not present"):
        return None
    if s in ("ok", "normal", "good", "running", "online", "enabled"):
        return OK
    if "warn" in s or "non-critical" in s or "noncritical" in s or "degrad" in s:
        return WARN
    if "crit" in s or "fail" in s or "bad" in s or "error" in s or "abnormal" in s or "fault" in s:
        return CRIT
    return UNKNOWN


def _key(idx: str) -> tuple:
    try:
        return tuple(int(x) for x in idx.split("."))
    except ValueError:
        return (idx,)


def rows(t: dict | None) -> list[tuple[str, dict]]:
    return sorted((t or {}).items(), key=lambda kv: _key(kv[0]))[:512]


def item(name: Any, health: str | None, **extra) -> dict:
    """A component. Unknown health is left out (same meaning for central and the UI) so a central older than
    0.6.0, which treats any PSU health other than "OK" as degraded, does not flag unknown sensors."""
    out = {"name": (text(name) or "?")[:80]}
    if health and health != UNKNOWN:
        out["health"] = health
    out.update({k: v for k, v in extra.items() if v is not None})
    return out


def capped(items: list[dict]) -> list[dict]:
    return items[:MAX_ITEMS]


# ------------------------------------------------------------------ model
@dataclass(frozen=True)
class Table:
    base: str                      # the table *entry* OID, e.g. 1.3.6.1.2.1.47.1.1.1.1
    cols: tuple[tuple[str, int], ...]
    ttl: int = 0                   # seconds the rows may be reused (static inventory); 0 = every poll

    @property
    def columns(self) -> dict[str, int]:
        return dict(self.cols)


def T(base: str, ttl: int = 0, **cols: int) -> Table:
    return Table(base, tuple(cols.items()), ttl)


@dataclass
class Module:
    name: str
    scalars: dict[str, str] = field(default_factory=dict)
    tables: dict[str, Table] = field(default_factory=dict)
    parse: Callable[[dict, dict], dict] | None = None
    fallback: bool = False         # only fills keys no earlier module produced
    # walk these tables only when another table of the module returned rows: {"names": "sensors"}
    needs: dict[str, str] = field(default_factory=dict)


@dataclass
class Profile:
    key: str
    label: str
    vendor: str                    # NetWatch vendor value this profile belongs to (device form)
    modules: list[Module]
    sys_oids: tuple[str, ...] = ()  # sysObjectID prefixes
    descr: str | None = None       # sysDescr regex
    probe: str | None = None       # OID whose presence identifies the device (net-snmp based appliances)


# ------------------------------------------------------------------ standard MIB modules
# ENTITY-MIB entPhysicalTable: entPhysicalClass(5) Name(7) SoftwareRev(10) SerialNum(11) ModelName(13)
ENTITY = T("1.3.6.1.2.1.47.1.1.1.1", ttl=900, cls=5, name=7, sw=10, serial=11, model=13)
ENT_CHASSIS, ENT_PSU, ENT_FAN = 3, 6, 7


def ent_name(ent: dict, idx: str, fallback: str) -> str:
    return text((ent.get(idx) or {}).get("name")) or fallback


def _parse_entity_inventory(s: dict, t: dict) -> dict:
    for _, r in rows(t.get("ent")):
        if num(r.get("cls")) == ENT_CHASSIS and (text(r.get("model")) or text(r.get("serial"))):
            return {"model": text(r.get("model")), "serial": text(r.get("serial")), "firmware": text(r.get("sw"))}
    return {}


ENTITY_INVENTORY = Module("entity_inventory", tables={"ent": ENTITY}, parse=_parse_entity_inventory,
                          fallback=True)

# ENTITY-SENSOR-MIB entPhySensorTable: Type(1) Scale(2) Precision(3) Value(4) OperStatus(5)
SENSOR_TYPES = {3: "voltages", 4: "voltages", 8: "temperatures", 10: "fans"}
SENSOR_SCALE = {7: -6, 8: -3, 9: 0, 10: 3, 11: 6}  # micro, milli, units, kilo, mega


def _parse_entity_sensors(s: dict, t: dict) -> dict:
    out: dict[str, list] = {"temperatures": [], "fans": [], "voltages": []}
    ent = t.get("ent") or {}
    for idx, r in rows(t.get("sens")):
        kind = SENSOR_TYPES.get(num(r.get("type")))
        status = num(r.get("status"))
        if not kind or status == 2:  # unavailable
            continue
        health = OK if status == 1 else CRIT if status == 3 else UNKNOWN
        raw = num(r.get("value"))
        if raw is None:
            continue
        value = raw * 10 ** SENSOR_SCALE.get(num(r.get("scale")), 0) / 10 ** (num(r.get("prec")) or 0)
        name = ent_name(ent, idx, f"sensor {idx}")
        if kind == "temperatures":
            out[kind].append(item(name, health, c=round(value, 1)))
        elif kind == "fans":
            out[kind].append(item(name, health, rpm=int(value)))
        else:
            out[kind].append(item(name, health, volts=round(value, 2)))
    return {k: capped(v) for k, v in out.items() if v}


ENTITY_SENSORS = Module("entity_sensors", tables={
    "sens": T("1.3.6.1.2.1.99.1.1.1", type=1, scale=2, prec=3, value=4, status=5),
    "ent": ENTITY}, needs={"ent": "sens"}, parse=_parse_entity_sensors, fallback=True)

# HOST-RESOURCES-MIB hrProcessorLoad / hrStorageTable, UCD-SNMP-MIB memory (net-snmp: Linux, NAS, EdgeOS)
HR_RAM, HR_FIXED, HR_NETWORK = "1.3.6.1.2.1.25.2.1.2", "1.3.6.1.2.1.25.2.1.4", "1.3.6.1.2.1.25.2.1.10"


def _parse_host_resources(s: dict, t: dict) -> dict:
    out: dict[str, Any] = {}
    loads = [num(r.get("load")) for _, r in rows(t.get("cpu"))]
    loads = [x for x in loads if x is not None]
    if loads:
        out["cpu_pct"] = round(sum(loads) / len(loads), 1)
    elif num(s.get("ss_cpu_idle")) is not None:
        out["cpu_pct"] = max(0, 100 - num(s["ss_cpu_idle"]))
    storage, ram = [], None
    for _, r in rows(t.get("storage")):
        typ, units = str(r.get("type") or ""), num(r.get("units")) or 0
        size, used = num(r.get("size")), num(r.get("used"))
        if size is None or used is None or units <= 0 or size <= 0:
            continue
        size, used = size % 2 ** 32, used % 2 ** 32  # Integer32 wrap on large volumes
        if typ == HR_RAM:
            ram = (size * units, used * units)
        elif typ in (HR_FIXED, HR_NETWORK):
            storage.append({"name": (text(r.get("descr")) or "?")[:80], "size_bytes": size * units,
                            "used_bytes": used * units, "pct": pct(used, size)})
    total, avail = num(s.get("mem_total_kb")), num(s.get("mem_avail_kb"))
    if total and avail is not None:  # UCD: what LibreNMS/Zabbix use for Linux (buffers + cache are free)
        free = avail + (num(s.get("mem_buffer_kb")) or 0) + (num(s.get("mem_cached_kb")) or 0)
        out["mem_total_bytes"] = int(total * 1024)
        out["mem_pct"] = round(100.0 * max(0, total - free) / total, 1)
    elif ram:
        out["mem_total_bytes"], out["mem_pct"] = ram[0], pct(ram[1], ram[0])
    if storage:
        out["storage"] = capped(storage)
    return out


HOST_RESOURCES = Module("host_resources", scalars={
    "mem_total_kb": "1.3.6.1.4.1.2021.4.5.0",     # UCD-SNMP-MIB memTotalReal
    "mem_avail_kb": "1.3.6.1.4.1.2021.4.6.0",     # memAvailReal
    "mem_buffer_kb": "1.3.6.1.4.1.2021.4.14.0",   # memBuffer
    "mem_cached_kb": "1.3.6.1.4.1.2021.4.15.0",   # memCached
    "ss_cpu_idle": "1.3.6.1.4.1.2021.11.11.0",    # ssCpuIdle
}, tables={
    "cpu": T("1.3.6.1.2.1.25.3.3.1", load=2),                                   # hrProcessorLoad
    "storage": T("1.3.6.1.2.1.25.2.3.1", type=2, descr=3, units=4, size=5, used=6),  # hrStorageTable
}, parse=_parse_host_resources, fallback=True)

# UPS-MIB (RFC 1628)
UPS_BATTERY = {1: "unknown", 2: "normal", 3: "low", 4: "depleted"}
UPS_SOURCE = {1: "other", 2: "none", 3: "normal", 4: "bypass", 5: "battery", 6: "booster", 7: "reducer"}


def _ups_health(*, on_battery: bool, battery: str | None, replace: bool = False, failed: bool = False) -> str:
    if failed or battery in ("low", "depleted", "fault"):
        return CRIT
    if on_battery or replace:
        return WARN
    return OK


def _parse_ups_mib(s: dict, t: dict) -> dict:
    if all(s.get(k) is None for k in ("battery_status", "charge", "source")):
        return {}
    battery = UPS_BATTERY.get(num(s.get("battery_status")))
    source = UPS_SOURCE.get(num(s.get("source")))
    inputs = [num(r.get("volts")) for _, r in rows(t.get("input"))]
    outputs = rows(t.get("output"))
    on_batt = source == "battery"
    ups = {
        "battery_pct": num(s.get("charge")), "runtime_minutes": num(s.get("minutes")),
        "seconds_on_battery": num(s.get("secs_on_battery")), "battery_status": battery,
        "temp_c": num(s.get("battery_temp")), "output_source": source, "on_battery": on_batt,
        "input_v": next((v for v in inputs if v), None),
        "output_v": next((num(r.get("volts")) for _, r in outputs if num(r.get("volts"))), None),
        "load_pct": max((num(r.get("load")) or 0 for _, r in outputs), default=None),
        "alarms": num(s.get("alarms")),
    }
    ups["health"] = _ups_health(on_battery=on_batt, battery=battery)
    if (ups["alarms"] or 0) > 0 and ups["health"] == OK:
        ups["health"] = WARN
    out = {"ups": {k: v for k, v in ups.items() if v is not None}, "model": text(s.get("model"))}
    out["health"] = ups["health"]
    return out


UPS_MIB = Module("ups_mib", scalars={
    "model": "1.3.6.1.2.1.33.1.1.2.0",            # upsIdentModel
    "battery_status": "1.3.6.1.2.1.33.1.2.1.0",   # upsBatteryStatus
    "secs_on_battery": "1.3.6.1.2.1.33.1.2.2.0",  # upsSecondsOnBattery
    "minutes": "1.3.6.1.2.1.33.1.2.3.0",          # upsEstimatedMinutesRemaining
    "charge": "1.3.6.1.2.1.33.1.2.4.0",           # upsEstimatedChargeRemaining (%)
    "battery_temp": "1.3.6.1.2.1.33.1.2.7.0",     # upsBatteryTemperature
    "source": "1.3.6.1.2.1.33.1.4.1.0",           # upsOutputSource
    "alarms": "1.3.6.1.2.1.33.1.6.1.0",           # upsAlarmsPresent
}, tables={
    "input": T("1.3.6.1.2.1.33.1.3.3.1", volts=3),              # upsInputVoltage
    "output": T("1.3.6.1.2.1.33.1.4.4.1", volts=2, load=5),     # upsOutputVoltage, upsOutputPercentLoad
}, parse=_parse_ups_mib, fallback=True)

# Printer-MIB (RFC 3805) prtMarkerSuppliesTable + HOST-RESOURCES printer / device status
PRINTER_STATUS = {1: "other", 2: "unknown", 3: "idle", 4: "printing", 5: "warmup"}
HR_DEVICE_HEALTH = {2: OK, 3: WARN, 4: OK, 5: CRIT}  # running, warning, testing, down
SUPPLY_RECEPTACLE = 4  # receptacleThatIsFilled (waste toner): the level counts up


def _parse_printer(s: dict, t: dict) -> dict:
    supplies = []
    for _, r in rows(t.get("supplies")):
        level, cap = num(r.get("level")), num(r.get("max"))
        waste = num(r.get("cls")) == SUPPLY_RECEPTACLE
        p = round(100.0 * level / cap) if level is not None and cap and cap > 0 and level >= 0 else None
        if p is not None:
            p = max(0, min(100, p))
            if waste:
                health = CRIT if p >= 100 else WARN if p >= 90 else OK
            else:
                health = CRIT if p <= 0 else WARN if p <= 10 else OK
            state = None
        else:
            health, state = (OK, "some remaining") if level == -3 else (UNKNOWN, "unknown")
        supplies.append(item(r.get("desc"), health, level_pct=p, state=state, kind="waste" if waste else "supply"))
    out: dict[str, Any] = {}
    if supplies:
        out["supplies"] = capped(supplies)
    if s.get("printer_status") is not None:
        out["printer_status"] = PRINTER_STATUS.get(num(s.get("printer_status")), "unknown")
    if s.get("device_status") is not None:
        out["health"] = HR_DEVICE_HEALTH.get(num(s.get("device_status")), UNKNOWN)
    out["serial"] = text(s.get("serial"))
    return out


PRINTER = Module("printer", scalars={
    "printer_status": "1.3.6.1.2.1.25.3.5.1.1.1",  # hrPrinterStatus.1
    "device_status": "1.3.6.1.2.1.25.3.2.1.5.1",   # hrDeviceStatus.1
    "serial": "1.3.6.1.2.1.43.5.1.1.17.1",         # prtGeneralSerialNumber.1
}, tables={
    # prtMarkerSuppliesClass(4) Description(6) MaxCapacity(8) Level(9)
    "supplies": T("1.3.6.1.2.1.43.11.1.1", cls=4, desc=6, max=8, level=9),
}, parse=_parse_printer)

STANDARD = [HOST_RESOURCES, ENTITY_SENSORS, ENTITY_INVENTORY]

# ------------------------------------------------------------------ Dell iDRAC (IDRAC-MIB-SMIv2)
IDRAC = "1.3.6.1.4.1.674.10892.5"
DELL_STATUS = {1: UNKNOWN, 2: UNKNOWN, 3: OK, 4: WARN, 5: CRIT, 6: CRIT}  # ObjectStatusEnum
DELL_POWER = {1: "Other", 2: "Unknown", 3: "Off", 4: "On"}
DELL_PDISK_STATE = {1: "unknown", 2: "ready", 3: "online", 4: "foreign", 5: "offline", 6: "blocked", 7: "failed",
                    8: "non-RAID", 9: "removed", 10: "read-only"}
DELL_VDISK_STATE = {1: "unknown", 2: "online", 3: "failed", 4: "degraded"}
DELL_VDISK_HEALTH = {1: UNKNOWN, 2: OK, 3: CRIT, 4: CRIT}
DELL_LAYOUT = {1: "other", 2: "RAID 0", 3: "RAID 1", 4: "RAID 5", 5: "RAID 6", 6: "RAID 10", 7: "RAID 50",
               8: "RAID 60", 9: "concatenated RAID 1", 10: "concatenated RAID 5"}
MB = 1024 * 1024


def _dell(v) -> str | None:
    return DELL_STATUS.get(num(v)) if v is not None else None


def _parse_idrac(s: dict, t: dict) -> dict:
    out: dict[str, Any] = {
        "health": _dell(s.get("global")), "storage_health": _dell(s.get("storage")),
        "power_state": DELL_POWER.get(num(s.get("power"))) if s.get("power") is not None else None,
        "model": text(s.get("model")), "service_tag": text(s.get("tag")), "serial": text(s.get("tag")),
        "firmware": text(s.get("fw")),
    }
    out["psus"] = [item(r.get("name") or f"PSU {i}", _dell(r.get("status"))) for i, r in rows(t.get("psu"))]
    out["fans"] = [item(r.get("name") or f"Fan {i}", _dell(r.get("status")), rpm=num(r.get("rpm")))
                   for i, r in rows(t.get("fan"))]
    out["temperatures"] = [item(r.get("name") or f"Probe {i}", _dell(r.get("status")),
                                c=round(num(r.get("reading")) / 10, 1) if num(r.get("reading")) is not None else None)
                           for i, r in rows(t.get("temp"))]
    out["voltages"] = [item(r.get("name") or f"Voltage {i}", _dell(r.get("status")),
                            volts=round(num(r.get("reading")) / 1000, 2) if num(r.get("reading")) else None)
                       for i, r in rows(t.get("volt"))]
    out["dimms"] = [item(r.get("name") or f"DIMM {i}", _dell(r.get("status"))) for i, r in rows(t.get("mem"))]
    out["cpus"] = [item(f"CPU {n}", _dell(r.get("status"))) for n, (_, r) in enumerate(rows(t.get("cpu")), 1)]
    out["controllers"] = [item(r.get("name") or f"Controller {i}", _dell(r.get("status")))
                          for i, r in rows(t.get("ctrl"))]
    out["disks"] = [item(r.get("name") or f"Disk {i}", _dell(r.get("status")),
                         state=DELL_PDISK_STATE.get(num(r.get("state"))), model=text(r.get("model")),
                         serial=text(r.get("serial")),
                         size_bytes=int(num(r.get("size_mb")) * MB) if num(r.get("size_mb")) else None)
                    for i, r in rows(t.get("pdisk"))]
    out["volumes"] = [item(r.get("name") or f"Virtual disk {i}", DELL_VDISK_HEALTH.get(num(r.get("state")), UNKNOWN),
                           state=DELL_VDISK_STATE.get(num(r.get("state"))), raid=DELL_LAYOUT.get(num(r.get("layout"))),
                           size_bytes=int(num(r.get("size_mb")) * MB) if num(r.get("size_mb")) else None)
                      for i, r in rows(t.get("vdisk"))]
    if out["dimms"]:
        out["memory_health"] = worst_of(out["dimms"])
    if out["cpus"]:
        out["cpu_health"] = worst_of(out["cpus"])
    return {k: (capped(v) if isinstance(v, list) else v) for k, v in out.items()}


DELL_IDRAC = Module("dell_idrac", scalars={
    "global": f"{IDRAC}.2.1.0",       # globalSystemStatus
    "storage": f"{IDRAC}.2.3.0",      # globalStorageStatus
    "power": f"{IDRAC}.2.4.0",        # systemPowerState
    "tag": f"{IDRAC}.1.3.2.0",        # systemServiceTag
    "model": f"{IDRAC}.1.3.12.0",     # systemModelName
    "fw": f"{IDRAC}.1.1.8.0",         # racFirmwareVersion
}, tables={
    "psu": T(f"{IDRAC}.4.600.12.1", status=5, name=8),               # powerSupplyStatus / LocationName
    "fan": T(f"{IDRAC}.4.700.12.1", status=5, rpm=6, name=8),        # coolingDeviceStatus / Reading / Location
    "temp": T(f"{IDRAC}.4.700.20.1", status=5, reading=6, name=8),   # temperatureProbe* (reading in 0.1 C)
    "volt": T(f"{IDRAC}.4.600.20.1", status=5, reading=6, name=8),   # voltageProbe* (reading in mV)
    "mem": T(f"{IDRAC}.4.1100.50.1", status=5, name=8),              # memoryDeviceStatus / LocationName
    "cpu": T(f"{IDRAC}.4.1100.30.1", status=5),                      # processorDeviceStatus
    "ctrl": T(f"{IDRAC}.5.1.20.130.1.1", name=2, status=38),         # controllerName / ComponentStatus
    # physicalDiskName(2) State(4) ModelNumber(6) SerialNo(7) CapacityInMB(11) ComponentStatus(24)
    "pdisk": T(f"{IDRAC}.5.1.20.130.4.1", name=2, state=4, model=6, serial=7, size_mb=11, status=24),
    # virtualDiskName(2) State(4) SizeInMB(6) Layout(13)
    "vdisk": T(f"{IDRAC}.5.1.20.140.1.1", name=2, state=4, size_mb=6, layout=13),
}, parse=_parse_idrac)

# ------------------------------------------------------------------ HPE iLO (CPQHLTH / CPQSTDEQ / CPQIDA)
CPQ = "1.3.6.1.4.1.232"
CPQ_COND = {1: UNKNOWN, 2: OK, 3: WARN, 4: CRIT}  # other, ok, degraded, failed
CPQ_LOCALE = {1: "Other", 2: "Unknown", 3: "System", 4: "System board", 5: "I/O board", 6: "CPU", 7: "Memory",
              8: "Storage", 9: "Removable media", 10: "Power supply", 11: "Ambient", 12: "Chassis",
              13: "Bridge card"}
CPQ_PRESENT = 3
CPQ_DRIVE = {1: UNKNOWN, 2: OK, 3: CRIT, 4: WARN, 5: OK, 6: OK, 7: OK, 8: WARN, 9: WARN}
CPQ_DRIVE_STATE = {1: "other", 2: "ok", 3: "failed", 4: "predictive failure", 5: "erasing", 6: "erase done",
                   7: "erase queued", 8: "SSD wear out", 9: "not authenticated"}
CPQ_LDRIVE = {1: UNKNOWN, 2: OK, 3: CRIT, 4: UNKNOWN, 5: WARN, 6: WARN, 7: WARN, 8: CRIT, 9: CRIT, 10: CRIT,
              11: CRIT, 12: OK, 13: UNKNOWN, 14: OK, 15: WARN}
CPQ_LDRIVE_STATE = {1: "other", 2: "ok", 3: "failed", 4: "unconfigured", 5: "recovering", 6: "ready for rebuild",
                    7: "rebuilding", 8: "wrong drive", 9: "bad connect", 10: "overheating", 11: "shutdown",
                    12: "expanding", 13: "not available", 14: "queued for expansion",
                    15: "multipath access degraded"}
CPQ_FTOL = {2: "RAID 0", 3: "RAID 1/10", 4: "RAID 4", 5: "RAID 5", 7: "RAID 6 (ADG)", 8: "RAID 50", 9: "RAID 60",
            10: "RAID 1 ADM", 11: "RAID 10 ADM"}


def _cpq(v) -> str | None:
    return CPQ_COND.get(num(v)) if v is not None else None


def _parse_ilo(s: dict, t: dict) -> dict:
    out: dict[str, Any] = {"health": _cpq(s.get("overall")), "model": text(s.get("model")),
                           "serial": text(s.get("serial"))}
    out["fans"] = [item(f"Fan {i} ({CPQ_LOCALE.get(num(r.get('locale')), '?')})", _cpq(r.get("cond")))
                   for i, r in rows(t.get("fan")) if num(r.get("present")) in (None, CPQ_PRESENT)]
    out["temperatures"] = [item(f"{CPQ_LOCALE.get(num(r.get('locale')), 'Sensor')} {i}", _cpq(r.get("cond")),
                                c=num(r.get("c")))
                           for i, r in rows(t.get("temp")) if (num(r.get("c")) or 0) > 0]
    out["psus"] = [item(f"PSU {num(r.get('bay')) or i}", _cpq(r.get("cond")), watts=num(r.get("used")))
                   for i, r in rows(t.get("psu")) if num(r.get("present")) in (None, CPQ_PRESENT)]
    out["controllers"] = [item(f"Smart Array {i}", _cpq(r.get("cond"))) for i, r in rows(t.get("ctrl"))]
    out["disks"] = [item(text(r.get("loc")) or f"Drive {i}", CPQ_DRIVE.get(num(r.get("status")), UNKNOWN),
                         state=CPQ_DRIVE_STATE.get(num(r.get("status"))), model=text(r.get("model")),
                         serial=text(r.get("serial")),
                         size_bytes=int(num(r.get("size_mb")) * MB) if num(r.get("size_mb")) else None)
                    for i, r in rows(t.get("drv"))]
    out["volumes"] = [item(f"Logical drive {i.split('.')[-1]}", CPQ_LDRIVE.get(num(r.get("status")), UNKNOWN),
                           state=CPQ_LDRIVE_STATE.get(num(r.get("status"))), raid=CPQ_FTOL.get(num(r.get("ftol"))),
                           size_bytes=int(num(r.get("size_mb")) * MB) if num(r.get("size_mb")) else None)
                      for i, r in rows(t.get("ldrv"))]
    return {k: (capped(v) if isinstance(v, list) else v) for k, v in out.items()}


HPE_ILO = Module("hpe_ilo", scalars={
    "overall": f"{CPQ}.6.1.3.0",        # cpqHeMibCondition
    "model": f"{CPQ}.2.2.4.2.0",        # cpqSiProductName
    "serial": f"{CPQ}.2.2.2.1.0",       # cpqSiSysSerialNum
}, tables={
    "fan": T(f"{CPQ}.6.2.6.7.1", locale=3, present=4, cond=9),        # cpqHeFltTolFan Locale/Present/Condition
    "temp": T(f"{CPQ}.6.2.6.8.1", locale=3, c=4, cond=6),             # cpqHeTemperature Locale/Celsius/Condition
    "psu": T(f"{CPQ}.6.2.9.3.1", bay=2, present=3, cond=4, used=7),   # cpqHeFltTolPowerSupply Bay/Present/Cond/CapUsed
    "ctrl": T(f"{CPQ}.3.2.2.1.1", cond=6),                            # cpqDaCntlrCondition
    # cpqDaPhyDrv Model(3) Status(6) Size(45, MB) SerialNum(51) LocationString(64)
    "drv": T(f"{CPQ}.3.2.5.1.1", model=3, status=6, size_mb=45, serial=51, loc=64),
    "ldrv": T(f"{CPQ}.3.2.3.1.1", ftol=3, status=4, size_mb=9),       # cpqDaLogDrv FaultTol/Status/Size
}, parse=_parse_ilo)

# ------------------------------------------------------------------ Lenovo / IBM IMM (IMM-MIB)
IMM = "1.3.6.1.4.1.2.3.51.3"
IMM_HEALTH = {0: CRIT, 2: CRIT, 4: WARN, 255: OK}  # nonRecoverable, critical, nonCritical, normal


def _parse_imm(s: dict, t: dict) -> dict:
    out: dict[str, Any] = {"health": IMM_HEALTH.get(num(s.get("health"))) if s.get("health") is not None else None}
    out["temperatures"] = [item(r.get("name") or f"Temp {i}", OK, c=num(r.get("c")))
                           for i, r in rows(t.get("temp")) if num(r.get("c"))]
    out["fans"] = [item(r.get("name") or f"Fan {i}", health_text(r.get("health")), speed=text(r.get("speed")))
                   for i, r in rows(t.get("fan")) if health_text(r.get("health"))]
    out["psus"] = [item(r.get("name") or f"PSU {i}", health_text(r.get("health")))
                   for i, r in rows(t.get("psu")) if health_text(r.get("health"))]
    return {k: (capped(v) if isinstance(v, list) else v) for k, v in out.items()}


LENOVO_IMM = Module("lenovo_imm", scalars={"health": f"{IMM}.1.4.1.0"}, tables={   # systemHealthStat
    "temp": T(f"{IMM}.1.1.2.1", name=2, c=3),             # tempDescr / tempReading
    "fan": T(f"{IMM}.1.3.2.1", name=2, speed=3, health=10),  # fanDescr / fanSpeed / fanHealthStatus
    "psu": T(f"{IMM}.1.11.2.1", name=2, health=6),        # powerFruName / powerHealthStatus
}, parse=_parse_imm)

# ------------------------------------------------------------------ Cisco (CISCO-PROCESS / MEMORY-POOL / ENVMON / ENTITY-FRU-CONTROL)
CISCO_ENV = {1: OK, 2: WARN, 3: CRIT, 4: CRIT, 6: CRIT}  # normal, warning, critical, shutdown, (5 notPresent), notFunctioning
CISCO_FRU_POWER = {1: CRIT, 2: OK, 3: WARN, 4: CRIT, 5: CRIT, 6: CRIT, 7: CRIT, 8: CRIT, 9: WARN, 10: CRIT, 11: CRIT,
                   12: WARN}
CISCO_FANTRAY = {1: UNKNOWN, 2: OK, 3: CRIT, 4: WARN}


def _parse_cisco(s: dict, t: dict) -> dict:
    out: dict[str, Any] = {}
    cpu = [num(r.get("min1")) if num(r.get("min1")) is not None else num(r.get("sec5")) for _, r in rows(t.get("cpu"))]
    cpu = [c for c in cpu if c is not None]
    if cpu:
        out["cpu_pct"] = round(sum(cpu) / len(cpu), 1)
    pools = rows(t.get("mem"))
    proc = next((r for _, r in pools if (text(r.get("name")) or "").lower().startswith("processor")),
                pools[0][1] if pools else None)
    if proc and num(proc.get("used")) is not None and num(proc.get("free")) is not None:
        total = num(proc["used"]) + num(proc["free"])
        out["mem_pct"] = pct(proc["used"], total)
    ent = t.get("ent") or {}
    out["temperatures"] = [item(r.get("descr") or f"Temp {i}", CISCO_ENV.get(num(r.get("state")), UNKNOWN),
                                c=num(r.get("value")))
                           for i, r in rows(t.get("temp")) if num(r.get("state")) != 5]
    fans = [item(r.get("descr") or f"Fan {i}", CISCO_ENV.get(num(r.get("state")), UNKNOWN))
            for i, r in rows(t.get("fan")) if num(r.get("state")) != 5]
    psus = [item(r.get("descr") or f"PSU {i}", CISCO_ENV.get(num(r.get("state")), UNKNOWN))
            for i, r in rows(t.get("psu")) if num(r.get("state")) != 5]
    if not fans:
        fans = [item(ent_name(ent, i, f"Fan tray {i}"), CISCO_FANTRAY.get(num(r.get("oper")), UNKNOWN))
                for i, r in rows(t.get("fantray"))]
    if not psus:
        psus = [item(ent_name(ent, i, f"PSU {i}"), CISCO_FRU_POWER.get(num(r.get("oper")), UNKNOWN))
                for i, r in rows(t.get("fru")) if num((ent.get(i) or {}).get("cls")) == ENT_PSU]
    out["fans"], out["psus"] = fans, psus
    return {k: (capped(v) if isinstance(v, list) else v) for k, v in out.items()}


CISCO = Module("cisco", tables={
    "cpu": T("1.3.6.1.4.1.9.9.109.1.1.1.1", sec5=6, min1=7),        # cpmCPUTotal5secRev / 1minRev
    "mem": T("1.3.6.1.4.1.9.9.48.1.1.1", name=2, used=5, free=6),   # ciscoMemoryPool Name/Used/Free
    "temp": T("1.3.6.1.4.1.9.9.13.1.3.1", descr=2, value=3, state=6),  # ciscoEnvMonTemperatureStatus*
    "fan": T("1.3.6.1.4.1.9.9.13.1.4.1", descr=2, state=3),         # ciscoEnvMonFanStatusDescr / State
    "psu": T("1.3.6.1.4.1.9.9.13.1.5.1", descr=2, state=3),         # ciscoEnvMonSupplyStatusDescr / State
    "fru": T("1.3.6.1.4.1.9.9.117.1.1.2.1", oper=2),                # cefcFRUPowerOperStatus
    "fantray": T("1.3.6.1.4.1.9.9.117.1.4.1.1", oper=1),            # cefcFanTrayOperStatus
    "ent": ENTITY,
}, needs={"ent": "fru|fantray"}, parse=_parse_cisco)

# ------------------------------------------------------------------ Fortinet FortiGate (FORTINET-FORTIGATE-MIB)
FG = "1.3.6.1.4.1.12356.101"
HA_MODES = {1: "standalone", 2: "active-active", 3: "active-passive"}


def classify_sensor(name: str) -> str:
    n = name.lower()
    if "fan" in n:
        return "fans"
    if re.search(r"\bpsu|power supply|\bps\d|\bpwr", n):
        return "psus"
    if re.search(r"temp|tmp|dts|thermal|\bcpu\d* core", n):
        return "temperatures"
    if re.search(r"volt|vcc|vdd|vtt|\bv\d|\d+v\b|\+\d", n):
        return "voltages"
    return "sensors"


def _parse_fortigate(s: dict, t: dict) -> dict:
    cap_kb, disk_mb, disk_cap = num(s.get("mem_cap_kb")), num(s.get("disk_mb")), num(s.get("disk_cap_mb"))
    out: dict[str, Any] = {
        "cpu_pct": num(s.get("cpu")), "mem_pct": num(s.get("mem")), "sessions": num(s.get("sessions")),
        "mem_total_bytes": int(cap_kb * 1024) if cap_kb else None, "firmware": text(s.get("version")),
        "serial": text(s.get("serial")),
        "ha_mode": HA_MODES.get(num(s.get("ha_mode")), text(s.get("ha_mode"))) if s.get("ha_mode") is not None else None,
    }
    if disk_cap:
        out["storage"] = [{"name": "log disk", "size_bytes": int(disk_cap * MB), "used_bytes": int((disk_mb or 0) * MB),
                           "pct": pct(disk_mb or 0, disk_cap)}]
    groups: dict[str, list] = {}
    for i, r in rows(t.get("hw")):
        name = text(r.get("name")) or f"sensor {i}"
        kind = classify_sensor(name)
        health = CRIT if num(r.get("alarm")) == 1 else OK
        value = num(r.get("value"))
        extra = {"temperatures": {"c": value}, "fans": {"rpm": value}, "voltages": {"volts": value}}.get(kind, {})
        groups.setdefault(kind, []).append(item(name, health, **extra))
    out.update({k: capped(v) for k, v in groups.items()})
    if out.get("ha_mode") and out["ha_mode"] != "standalone":
        out["ha_members"] = [item(r.get("host") or r.get("serial") or f"member {i}",
                                  OK if num(r.get("sync")) == 1 else WARN, serial=text(r.get("serial")),
                                  state="synchronized" if num(r.get("sync")) == 1 else "out of sync")
                             for i, r in rows(t.get("ha"))]
    return out


FORTIGATE = Module("fortigate", scalars={
    "cpu": f"{FG}.4.1.3.0",            # fgSysCpuUsage
    "mem": f"{FG}.4.1.4.0",            # fgSysMemUsage
    "mem_cap_kb": f"{FG}.4.1.5.0",     # fgSysMemCapacity
    "disk_mb": f"{FG}.4.1.6.0",        # fgSysDiskUsage
    "disk_cap_mb": f"{FG}.4.1.7.0",    # fgSysDiskCapacity
    "sessions": f"{FG}.4.1.8.0",       # fgSysSesCount
    "version": f"{FG}.4.1.1.0",        # fgSysVersion
    "ha_mode": f"{FG}.13.1.1.0",       # fgHaSystemMode
    "serial": "1.3.6.1.4.1.12356.100.1.1.1.0",  # fnSysSerial (FORTINET-CORE-MIB)
}, tables={
    "hw": T(f"{FG}.4.3.2.1", name=2, value=3, alarm=4),        # fgHwSensorEntName / Value / AlarmStatus
    "ha": T(f"{FG}.13.2.1.1", serial=2, host=11, sync=12),     # fgHaStatsSerial / Hostname / SyncStatus
}, parse=_parse_fortigate)

# ------------------------------------------------------------------ HPE Aruba / ProCurve (STATISTICS / NETSWITCH / HP-ICF-CHASSIS)
PROCURVE_SENSOR = {1: UNKNOWN, 2: CRIT, 3: WARN, 4: OK}  # unknown, bad, warning, good, (5 notPresent)


def _parse_procurve(s: dict, t: dict) -> dict:
    out: dict[str, Any] = {"cpu_pct": num(s.get("cpu"))}
    mem = [(num(r.get("total")), num(r.get("free"))) for _, r in rows(t.get("mem"))]
    mem = [(a, b) for a, b in mem if a]
    if mem:
        total, free = sum(a for a, _ in mem), sum(b or 0 for _, b in mem)
        out["mem_total_bytes"], out["mem_pct"] = total, pct(total - free, total)
    for i, r in rows(t.get("sensor")):
        if num(r.get("status")) == 5:
            continue
        name = text(r.get("descr")) or f"Sensor {i}"
        kind = classify_sensor(name)
        out.setdefault(kind, []).append(item(name, PROCURVE_SENSOR.get(num(r.get("status")), UNKNOWN)))
    return out


ARUBA = Module("hpe_procurve", scalars={
    "cpu": "1.3.6.1.4.1.11.2.14.11.5.1.9.6.1.0",          # hpSwitchCpuStat
}, tables={
    "mem": T("1.3.6.1.4.1.11.2.14.11.5.1.1.2.1.1.1", total=5, free=6),   # hpLocalMemTotalBytes / FreeBytes
    "sensor": T("1.3.6.1.4.1.11.2.14.11.1.2.6.1", status=4, descr=7),     # hpicfSensorStatus / Descr
}, parse=_parse_procurve)

# ------------------------------------------------------------------ Juniper (JUNIPER-MIB, JUNIPER-ALARM-MIB)
JNX_STATE = {1: UNKNOWN, 2: OK, 3: OK, 4: WARN, 5: WARN, 6: CRIT, 7: OK}  # running, ready, reset, fullSpeed, down, standby
JNX_ALARM_ON = 3


def _parse_juniper(s: dict, t: dict) -> dict:
    out: dict[str, Any] = {"serial": text(s.get("serial")), "model": text(s.get("descr"))}
    re_rows = [r for _, r in rows(t.get("op")) if "routing engine" in (text(r.get("descr")) or "").lower()]
    if re_rows:
        out["cpu_pct"] = max(num(r.get("cpu")) or 0 for r in re_rows)
        out["mem_pct"] = num(re_rows[0].get("buf"))
    temps, fans, psus = [], [], []
    for i, r in rows(t.get("op")):
        name = text(r.get("descr")) or f"component {i}"
        low, health = name.lower(), JNX_STATE.get(num(r.get("state")), UNKNOWN)
        if "fan" in low:
            fans.append(item(name, health))
        elif "pem" in low or "power supply" in low or "psu" in low:
            psus.append(item(name, health))
        if (num(r.get("temp")) or 0) > 0:
            temps.append(item(name, OK, c=num(r.get("temp"))))
    out.update({"temperatures": capped(temps), "fans": capped(fans), "psus": capped(psus)})
    red, yellow = num(s.get("red")), num(s.get("yellow"))
    if red is not None or yellow is not None:
        out["health"] = CRIT if red == JNX_ALARM_ON else WARN if yellow == JNX_ALARM_ON else OK
    return out


JUNIPER = Module("juniper", scalars={
    "descr": "1.3.6.1.4.1.2636.3.1.2.0",      # jnxBoxDescr
    "serial": "1.3.6.1.4.1.2636.3.1.3.0",     # jnxBoxSerialNo
    "yellow": "1.3.6.1.4.1.2636.3.4.2.2.1.0", # jnxYellowAlarmState
    "red": "1.3.6.1.4.1.2636.3.4.2.3.1.0",    # jnxRedAlarmState
}, tables={
    # jnxOperatingDescr(5) State(6) Temp(7) CPU(8) Buffer(11)
    "op": T("1.3.6.1.4.1.2636.3.1.13.1", descr=5, state=6, temp=7, cpu=8, buf=11),
}, parse=_parse_juniper)

# ------------------------------------------------------------------ MikroTik (MIKROTIK-MIB)
MTX = "1.3.6.1.4.1.14988.1.1"
MTX_UNITS = {1: "temperatures", 2: "fans", 3: "voltages"}  # celsius, rpm, dV


def _parse_mikrotik(s: dict, t: dict) -> dict:
    out: dict[str, Any] = {"serial": text(s.get("serial")), "firmware": text(s.get("fw"))}
    for i, r in rows(t.get("gauge")):
        kind = MTX_UNITS.get(num(r.get("unit")))
        value = num(r.get("value"))
        if not kind or value is None:
            continue
        name = text(r.get("name")) or f"gauge {i}"
        extra = {"temperatures": {"c": value}, "fans": {"rpm": value}, "voltages": {"volts": value / 10}}[kind]
        out.setdefault(kind, []).append(item(name, OK, **extra))
    if "temperatures" not in out and num(s.get("temp_dc")) is not None:
        out["temperatures"] = [item("Board", OK, c=num(s["temp_dc"]) / 10)]
    return out


MIKROTIK = Module("mikrotik", scalars={
    "temp_dc": f"{MTX}.3.10.0",   # mtxrHlTemperature (0.1 C)
    "serial": f"{MTX}.7.3.0",     # mtxrSerialNumber
    "fw": f"{MTX}.7.4.0",         # mtxrFirmwareVersion
}, tables={
    "gauge": T(f"{MTX}.3.100.1", name=2, value=3, unit=4),   # mtxrGaugeName / Value / Unit (RouterOS 7)
}, parse=_parse_mikrotik)

# ------------------------------------------------------------------ Palo Alto (PAN-COMMON-MIB)
PAN = "1.3.6.1.4.1.25461.2.1.2"


def _parse_paloalto(s: dict, t: dict) -> dict:
    out: dict[str, Any] = {
        "firmware": text(s.get("sw")), "serial": text(s.get("serial")), "sessions": num(s.get("sessions")),
        "session_util_pct": num(s.get("session_util")), "ha_mode": text(s.get("ha_mode")),
    }
    state, peer = text(s.get("ha_state")), text(s.get("ha_peer"))
    if out["ha_mode"] and out["ha_mode"].lower() != "disabled" and state:
        bad = {"suspended", "non-functional", "unknown"}
        out["ha_members"] = [item("local", WARN if state.lower() in bad else OK, state=state)]
        if peer:
            out["ha_members"].append(item("peer", WARN if peer.lower() in bad else OK, state=peer))
    return out


PALOALTO = Module("paloalto", scalars={
    "sw": f"{PAN}.1.1.0",            # panSysSwVersion
    "serial": f"{PAN}.1.3.0",        # panSysSerialNumber
    "ha_state": f"{PAN}.1.11.0",     # panSysHAState
    "ha_peer": f"{PAN}.1.12.0",      # panSysHAPeerState
    "ha_mode": f"{PAN}.1.13.0",      # panSysHAMode
    "session_util": f"{PAN}.3.1.0",  # panSessionUtilization
    "sessions": f"{PAN}.3.3.0",      # panSessionActive
}, parse=_parse_paloalto)

# ------------------------------------------------------------------ Huawei (HUAWEI-ENTITY-EXTENT-MIB)
HW = "1.3.6.1.4.1.2011.5.25.31.1.1"


def _parse_huawei(s: dict, t: dict) -> dict:
    ent, out = t.get("ent") or {}, {}
    st = rows(t.get("state"))
    cpus = [num(r.get("cpu")) for _, r in st if (num(r.get("cpu")) or 0) > 0]
    mems = [num(r.get("mem")) for _, r in st if (num(r.get("mem")) or 0) > 0]
    if cpus:
        out["cpu_pct"] = max(cpus)
    if mems:
        out["mem_pct"] = max(mems)
    out["temperatures"] = capped([item(ent_name(ent, i, f"Board {i}"), OK, c=num(r.get("temp")))
                                  for i, r in st if (num(r.get("temp")) or 0) > 0])
    out["fans"] = capped([item(f"Fan {i}", OK if num(r.get("state")) == 1 else CRIT, pct=num(r.get("speed")))
                          for i, r in rows(t.get("fan"))])
    return out


HUAWEI = Module("huawei", tables={
    "state": T(f"{HW}.1.1", cpu=5, mem=7, temp=11),     # hwEntityCpuUsage / MemUsage / Temperature
    "fan": T(f"{HW}.10.1", speed=5, state=7),           # hwEntityFanSpeed / hwEntityFanState
    "ent": ENTITY,
}, needs={"ent": "state"}, parse=_parse_huawei)

# ------------------------------------------------------------------ Synology (SYNOLOGY-SYSTEM / DISK / RAID-MIB)
SYN = "1.3.6.1.4.1.6574"
SYN_FAIL = {1: OK, 2: CRIT}
SYN_DISK = {1: OK, 2: OK, 3: WARN, 4: CRIT, 5: CRIT}
SYN_DISK_STATE = {1: "normal", 2: "initialized", 3: "not initialized", 4: "system partition failed", 5: "crashed"}
SYN_RAID_STATE = {1: "normal", 2: "repairing", 3: "migrating", 4: "expanding", 5: "deleting", 6: "creating",
                  7: "syncing", 8: "parity checking", 9: "assembling", 10: "canceling", 11: "degraded",
                  12: "crashed", 13: "data scrubbing"}
SYN_RAID = {1: OK, 2: WARN, 3: OK, 4: OK, 5: OK, 6: OK, 7: WARN, 8: OK, 9: OK, 10: OK, 11: CRIT, 12: CRIT, 13: OK}


def _parse_synology(s: dict, t: dict) -> dict:
    out: dict[str, Any] = {
        "health": SYN_FAIL.get(num(s.get("system"))) if s.get("system") is not None else None,
        "model": text(s.get("model")), "serial": text(s.get("serial")), "firmware": text(s.get("version")),
    }
    if num(s.get("temp")) is not None:
        out["temperatures"] = [item("System", OK, c=num(s.get("temp")))]
    if s.get("power") is not None:
        out["psus"] = [item("Power", SYN_FAIL.get(num(s.get("power")), UNKNOWN))]
    fans = [item(n, SYN_FAIL.get(num(s.get(k)), UNKNOWN)) for k, n in (("sys_fan", "System fan"), ("cpu_fan", "CPU fan"))
            if s.get(k) is not None]
    if fans:
        out["fans"] = fans
    out["disks"] = capped([item(r.get("id") or f"Disk {i}", SYN_DISK.get(num(r.get("status")), UNKNOWN),
                                state=SYN_DISK_STATE.get(num(r.get("status"))), model=text(r.get("model")),
                                temp_c=num(r.get("temp")))
                           for i, r in rows(t.get("disk"))])
    out["volumes"] = capped([item(r.get("name") or f"Volume {i}", SYN_RAID.get(num(r.get("status")), UNKNOWN),
                                  state=SYN_RAID_STATE.get(num(r.get("status"))), size_bytes=num(r.get("total")),
                                  free_bytes=num(r.get("free")))
                             for i, r in rows(t.get("raid"))])
    return out


SYNOLOGY = Module("synology", scalars={
    "system": f"{SYN}.1.1.0",     # systemStatus
    "temp": f"{SYN}.1.2.0",       # temperature
    "power": f"{SYN}.1.3.0",      # powerStatus
    "sys_fan": f"{SYN}.1.4.1.0",  # systemFanStatus
    "cpu_fan": f"{SYN}.1.4.2.0",  # cpuFanStatus
    "model": f"{SYN}.1.5.1.0",    # modelName
    "serial": f"{SYN}.1.5.2.0",   # serialNumber
    "version": f"{SYN}.1.5.3.0",  # version
}, tables={
    "disk": T(f"{SYN}.2.1.1", id=2, model=3, status=5, temp=6),        # diskID / Model / Status / Temperature
    "raid": T(f"{SYN}.3.1.1", name=2, status=3, free=4, total=5),      # raidName / Status / FreeSize / TotalSize
}, parse=_parse_synology)

# ------------------------------------------------------------------ QNAP (NAS-MIB)
QNAP = "1.3.6.1.4.1.24681.1.2"


def _parse_qnap(s: dict, t: dict) -> dict:
    total, free = size_bytes(s.get("mem_total")), size_bytes(s.get("mem_free"))
    out: dict[str, Any] = {"cpu_pct": num(s.get("cpu")), "model": text(s.get("model"))}
    if total:
        out["mem_total_bytes"], out["mem_pct"] = total, pct(total - (free or 0), total)
    if num(s.get("sys_temp")) is not None:
        out["temperatures"] = [item("System", OK, c=num(s.get("sys_temp")))]
    out["disks"] = capped([item(r.get("descr") or f"HDD {i}", health_text(r.get("smart")), model=text(r.get("model")),
                                temp_c=num(r.get("temp")), state=text(r.get("smart")))
                           for i, r in rows(t.get("hd")) if health_text(r.get("smart"))])
    out["fans"] = capped([item(r.get("descr") or f"Fan {i}", OK, rpm=num(r.get("speed")))
                          for i, r in rows(t.get("fan"))])
    return out


QNAP_NAS = Module("qnap", scalars={
    "cpu": f"{QNAP}.1.0",          # systemCPU-Usage ("x %")
    "mem_total": f"{QNAP}.2.0",    # systemTotalMem ("x MB")
    "mem_free": f"{QNAP}.3.0",     # systemFreeMem
    "sys_temp": f"{QNAP}.6.0",     # systemTemperature ("45 C/113 F")
    "model": f"{QNAP}.12.0",       # modelName
}, tables={
    "hd": T(f"{QNAP}.11.1", descr=2, temp=3, model=5, smart=7),   # hdDescr / hdTemperature / hdModel / hdSmartInfo
    "fan": T(f"{QNAP}.15.1", descr=2, speed=3),                   # sysFanDescr / sysFanSpeed
}, parse=_parse_qnap)

# ------------------------------------------------------------------ APC (PowerNet-MIB)
APC = "1.3.6.1.4.1.318.1.1.1"
APC_BATTERY = {1: "unknown", 2: "normal", 3: "low", 4: "fault"}
APC_OUTPUT = {1: "unknown", 2: "on line", 3: "on battery", 4: "on smart boost", 5: "timed sleeping",
              6: "software bypass", 7: "off", 8: "rebooting", 9: "switched bypass", 10: "hardware failure bypass",
              11: "sleeping until power return", 12: "on smart trim"}


def _parse_apc(s: dict, t: dict) -> dict:
    if all(s.get(k) is None for k in ("batt_status", "capacity", "out_status")):
        return {}
    out_status = num(s.get("out_status"))
    battery = APC_BATTERY.get(num(s.get("batt_status")))
    replace = num(s.get("replace")) == 2
    on_batt = out_status == 3
    runtime = num(s.get("runtime"))  # TimeTicks (1/100 s)
    ups = {
        "battery_pct": num(s.get("capacity")), "runtime_minutes": int(runtime // 6000) if runtime is not None else None,
        "load_pct": num(s.get("load")), "input_v": num(s.get("in_v")), "output_v": num(s.get("out_v")),
        "on_battery": on_batt, "battery_status": battery, "replace_battery": replace,
        "output_status": APC_OUTPUT.get(out_status), "temp_c": num(s.get("batt_temp")),
    }
    ups["health"] = _ups_health(on_battery=on_batt, battery=battery, replace=replace,
                                failed=out_status in (7, 10))
    return {"ups": {k: v for k, v in ups.items() if v is not None}, "health": ups["health"],
            "model": text(s.get("model")), "serial": text(s.get("serial")), "firmware": text(s.get("fw"))}


APC_UPS = Module("apc", scalars={
    "model": f"{APC}.1.1.1.0",        # upsBasicIdentModel
    "fw": f"{APC}.1.2.1.0",           # upsAdvIdentFirmwareRevision
    "serial": f"{APC}.1.2.3.0",       # upsAdvIdentSerialNumber
    "batt_status": f"{APC}.2.1.1.0",  # upsBasicBatteryStatus
    "capacity": f"{APC}.2.2.1.0",     # upsAdvBatteryCapacity (%)
    "batt_temp": f"{APC}.2.2.2.0",    # upsAdvBatteryTemperature
    "runtime": f"{APC}.2.2.3.0",      # upsAdvBatteryRunTimeRemaining (TimeTicks)
    "replace": f"{APC}.2.2.4.0",      # upsAdvBatteryReplaceIndicator
    "in_v": f"{APC}.3.2.1.0",         # upsAdvInputLineVoltage
    "out_status": f"{APC}.4.1.1.0",   # upsBasicOutputStatus
    "out_v": f"{APC}.4.2.1.0",        # upsAdvOutputVoltage
    "load": f"{APC}.4.2.3.0",         # upsAdvOutputLoad (%)
}, parse=_parse_apc)

# ------------------------------------------------------------------ profiles
PROFILES: list[Profile] = [
    Profile("dell_idrac", "Dell iDRAC", "dell", [DELL_IDRAC, *STANDARD], sys_oids=(IDRAC,), descr=r"iDRAC"),
    Profile("hpe_ilo", "HPE iLO / ProLiant", "hpe", [HPE_ILO, *STANDARD], sys_oids=("1.3.6.1.4.1.232",),
            descr=r"Integrated Lights-Out|\biLO\b"),
    Profile("lenovo", "Lenovo XCC / IMM", "lenovo", [LENOVO_IMM, *STANDARD],
            sys_oids=("1.3.6.1.4.1.19046", "1.3.6.1.4.1.2.3.51.3"), descr=r"XClarity|\bIMM2?\b"),
    Profile("supermicro", "Supermicro BMC (best effort)", "supermicro", list(STANDARD),
            sys_oids=("1.3.6.1.4.1.21317", "1.3.6.1.4.1.10876")),
    Profile("cisco", "Cisco", "cisco", [CISCO, *STANDARD], sys_oids=("1.3.6.1.4.1.9.",),
            descr=r"Cisco (IOS|NX-OS|Adaptive Security)"),
    Profile("fortigate", "Fortinet FortiGate", "fortinet", [FORTIGATE, *STANDARD],
            sys_oids=("1.3.6.1.4.1.12356.",), descr=r"^Forti"),
    Profile("aruba", "HPE Aruba / ProCurve", "aruba", [ARUBA, *STANDARD],
            sys_oids=("1.3.6.1.4.1.11.2.3.7.11", "1.3.6.1.4.1.47196", "1.3.6.1.4.1.14823"),
            descr=r"ProCurve|Aruba|ArubaOS"),
    Profile("juniper", "Juniper", "juniper", [JUNIPER, *STANDARD], sys_oids=("1.3.6.1.4.1.2636",), descr=r"JUNOS"),
    Profile("mikrotik", "MikroTik RouterOS", "mikrotik", [MIKROTIK, *STANDARD], sys_oids=("1.3.6.1.4.1.14988",),
            descr=r"RouterOS"),
    Profile("ubiquiti", "Ubiquiti UniFi / EdgeOS", "ubiquiti", list(STANDARD), sys_oids=("1.3.6.1.4.1.41112",),
            descr=r"EdgeOS|EdgeRouter|EdgeSwitch|UniFi|\bUBNT\b|\bUSW-|\bUAP"),
    Profile("paloalto", "Palo Alto Networks", "paloalto", [PALOALTO, *STANDARD], sys_oids=("1.3.6.1.4.1.25461",),
            descr=r"Palo Alto"),
    Profile("huawei", "Huawei", "huawei", [HUAWEI, *STANDARD], sys_oids=("1.3.6.1.4.1.2011",),
            descr=r"Huawei|\bVRP\b"),
    Profile("synology", "Synology DSM", "synology", [SYNOLOGY, *STANDARD], sys_oids=("1.3.6.1.4.1.6574",),
            probe=f"{SYN}.1.5.1.0"),
    Profile("qnap", "QNAP QTS", "qnap", [QNAP_NAS, *STANDARD], sys_oids=("1.3.6.1.4.1.24681",),
            probe=f"{QNAP}.12.0"),
    Profile("apc", "APC UPS (PowerNet)", "apc", [APC_UPS, UPS_MIB], sys_oids=("1.3.6.1.4.1.318",),
            descr=r"^APC ", probe=f"{APC}.1.1.1.0"),
    Profile("ups", "UPS (RFC 1628 UPS-MIB)", "ups", [UPS_MIB, ENTITY_INVENTORY], probe="1.3.6.1.2.1.33.1.1.2.0"),
    Profile("printer", "Printer (Printer-MIB)", "printer", [PRINTER, HOST_RESOURCES],
            sys_oids=("1.3.6.1.4.1.11.2.3.9", "1.3.6.1.4.1.2435", "1.3.6.1.4.1.1602", "1.3.6.1.4.1.1347",
                      "1.3.6.1.4.1.367", "1.3.6.1.4.1.253", "1.3.6.1.4.1.641", "1.3.6.1.4.1.1248",
                      "1.3.6.1.4.1.18334", "1.3.6.1.4.1.2385"),
            probe="1.3.6.1.2.1.25.3.5.1.1.1"),
    Profile("generic", "Generic (HOST-RESOURCES / ENTITY-SENSOR)", "other", list(STANDARD)),
]
BY_KEY = {p.key: p for p in PROFILES}
GENERIC = BY_KEY["generic"]
# device vendor (device form) -> candidate profiles; "auto" = detect from sysObjectID / sysDescr / probes
VENDOR_PROFILES: dict[str, list[str]] = {}
for _p in PROFILES:
    VENDOR_PROFILES.setdefault(_p.vendor, []).append(_p.key)
VENDOR_PROFILES["ibm"] = ["lenovo"]
VENDORS = ["auto", *VENDOR_PROFILES.keys()]
PROBES = {p.key: p.probe for p in PROFILES if p.probe}


def detect(sys_oid: str | None, sys_descr: str | None, probes: dict[str, Any] | None = None,
           candidates: list[str] | None = None) -> Profile:
    """Pick a profile: longest sysObjectID prefix, then sysDescr, then probe OIDs, then generic."""
    pool = [BY_KEY[k] for k in candidates] if candidates else PROFILES
    oid = (sys_oid or "").strip(".")
    best, best_len = None, 0
    for p in pool:
        for prefix in p.sys_oids:
            pre = prefix.rstrip(".")
            if (oid == pre or oid.startswith(pre + ".")) and len(pre) > best_len:
                best, best_len = p, len(pre)
    if best:
        return best
    for p in pool:
        if p.descr and sys_descr and re.search(p.descr, sys_descr, re.I):
            return p
    for p in pool:
        if p.probe and (probes or {}).get(p.key) not in (None, ""):
            return p
    if candidates:
        return pool[0]
    return GENERIC


def profile_for(vendor: str | None, sys_oid: str | None, sys_descr: str | None,
                probes: dict[str, Any] | None = None) -> Profile:
    v = (vendor or "other").lower()
    if v == "auto":
        return detect(sys_oid, sys_descr, probes)
    cands = VENDOR_PROFILES.get(v)
    return detect(sys_oid, sys_descr, probes, cands) if cands else GENERIC


# ------------------------------------------------------------------ collection
class SnmpError(Exception):
    pass


async def collect(client, profile: Profile, cache: dict | None = None, deadline: float | None = None) -> dict:
    """Run a profile against ``client`` (``await client.get([oid]) -> {oid: value}``,
    ``await client.walk(base, {field: col}) -> {index: {field: value}}``). A table that fails or times out is
    left out (central then keeps that section's previous state rather than declaring it recovered)."""
    cache = cache if cache is not None else {}
    now = time.monotonic()
    scalar_oids = sorted({oid for m in profile.modules for oid in m.scalars.values()})
    values = await client.get(scalar_oids) if scalar_oids else {}
    walked: dict[Table, dict] = {}
    errors: list[str] = []

    async def walk(t: Table) -> dict:
        if t in walked:
            return walked[t]
        hit = cache.get(t)
        if t.ttl and hit and now - hit[0] < t.ttl:
            walked[t] = hit[1]
            return hit[1]
        if deadline is not None and time.monotonic() > deadline:
            errors.append(f"skipped {t.base} (poll time budget)")
            walked[t] = None
            return None
        try:
            r = await client.walk(t.base, t.columns)
        except SnmpError as exc:
            errors.append(f"{t.base}: {exc}"[:120])
            r = None
        walked[t] = r
        if r is not None and t.ttl:
            cache[t] = (now, r)
        return r

    out: dict[str, Any] = {}
    for m in profile.modules:
        tabs: dict[str, dict | None] = {}
        for name, t in m.tables.items():
            if name in m.needs:
                continue
            tabs[name] = await walk(t)
        for name, dep in m.needs.items():
            if any(tabs.get(d) for d in dep.split("|")):
                tabs[name] = await walk(m.tables[name])
        s = {k: values.get(oid) for k, oid in m.scalars.items()}
        part = m.parse(s, {k: v for k, v in tabs.items() if v is not None}) if m.parse else {}
        for k, v in part.items():
            if v is None or v == [] or v == {}:
                continue
            if k in out:
                if not m.fallback and isinstance(out[k], list) and isinstance(v, list):
                    out[k] = capped(out[k] + v)
                continue
            out[k] = v
    temps = [x["c"] for x in out.get("temperatures", []) if isinstance(x.get("c"), (int, float))]
    if temps and "temp_c" not in out:
        out["temp_c"] = max(temps)
    if "health" not in out:
        comp = worst(*(worst_of(out.get(k)) for k in COMPONENT_LISTS),
                     *(out.get(k) for k in ("memory_health", "cpu_health", "storage_health")),
                     (out.get("ups") or {}).get("health"))
        if comp:
            out["health"] = comp
    if errors:
        out["poll_warnings"] = errors[:5]
    return out


COMPONENT_LISTS = ("psus", "fans", "temperatures", "voltages", "sensors", "disks", "volumes", "controllers", "dimms",
                   "cpus", "supplies", "ha_members")
