"""SNMP v2c / v3 polling (pysnmp asyncio)."""
import logging

from pysnmp.hlapi.v3arch.asyncio import (CommunityData, ContextData, ObjectIdentity, ObjectType, SnmpEngine,
                                         UdpTransportTarget, UsmUserData, get_cmd, usmAesCfb128Protocol,
                                         usmDESPrivProtocol, usmHMAC192SHA256AuthProtocol, usmHMACMD5AuthProtocol,
                                         usmHMACSHAAuthProtocol, usmNoPrivProtocol)

from .hostmap import hostmap

log = logging.getLogger("collector.snmp")

SYS = {
    "sys_descr": "1.3.6.1.2.1.1.1.0",
    "sys_uptime": "1.3.6.1.2.1.1.3.0",
    "sys_name": "1.3.6.1.2.1.1.5.0",
    "if_number": "1.3.6.1.2.1.2.1.0",
}
VENDOR = {
    "cisco": {
        "cpu_pct": "1.3.6.1.4.1.9.9.109.1.1.1.1.6.1",   # cpmCPUTotal5secRev
        "mem_used": "1.3.6.1.4.1.9.9.48.1.1.1.5.1",      # ciscoMemoryPoolUsed
        "mem_free": "1.3.6.1.4.1.9.9.48.1.1.1.6.1",      # ciscoMemoryPoolFree
        "temp_c": "1.3.6.1.4.1.9.9.13.1.3.1.3.1",        # ciscoEnvMonTemperatureStatusValue
    },
    "fortinet": {
        "cpu_pct": "1.3.6.1.4.1.12356.101.4.1.3.0",      # fgSysCpuUsage
        "mem_pct": "1.3.6.1.4.1.12356.101.4.1.4.0",      # fgSysMemUsage
        "sessions": "1.3.6.1.4.1.12356.101.4.1.8.0",     # fgSysSesCount
        "ha_mode": "1.3.6.1.4.1.12356.101.13.1.1.0",     # fgHaSystemMode
        "temp_c": "1.3.6.1.4.1.12356.101.4.3.2.1.3.1",   # fgHwSensorEntValue.1
    },
    "other": {"cpu_pct": "1.3.6.1.2.1.25.3.3.1.2.1"},    # hrProcessorLoad
}
IF_OPER = "1.3.6.1.2.1.2.2.1.8."
IF_DESCR = "1.3.6.1.2.1.2.2.1.2."
AUTH = {"SHA": usmHMACSHAAuthProtocol, "MD5": usmHMACMD5AuthProtocol, "SHA256": usmHMAC192SHA256AuthProtocol}
PRIV = {"AES": usmAesCfb128Protocol, "DES": usmDESPrivProtocol, "NONE": usmNoPrivProtocol}
HA_MODES = {1: "standalone", 2: "active-active", 3: "active-passive"}

_engine: SnmpEngine | None = None


def engine() -> SnmpEngine:
    global _engine
    if _engine is None:
        _engine = SnmpEngine()
    return _engine


def _auth(snmp: dict):
    if snmp.get("version") == "3" and snmp.get("v3"):
        v3 = snmp["v3"]
        return UsmUserData(v3["username"], authKey=v3.get("auth_key"), privKey=v3.get("priv_key"),
                           authProtocol=AUTH.get(v3.get("auth_protocol") or "SHA"),
                           privProtocol=PRIV.get(v3.get("priv_protocol") or "AES") if v3.get("priv_key")
                           else usmNoPrivProtocol)
    return CommunityData(snmp.get("community") or "public", mpModel=1)


def _val(v):
    s = v.prettyPrint()
    try:
        return int(s)
    except ValueError:
        return s


async def _get(auth, target, oids: dict[str, str]) -> tuple[dict, str | None]:
    err_ind, err_status, err_idx, var_binds = await get_cmd(
        engine(), auth, target, ContextData(), *[ObjectType(ObjectIdentity(o)) for o in oids.values()])
    if err_ind:
        return {}, str(err_ind)
    if err_status:
        return {}, f"{err_status.prettyPrint()} at {err_idx}"
    out = {}
    names = list(oids.keys())
    for name, (_, val) in zip(names, var_binds):
        if val.__class__.__name__ in ("NoSuchObject", "NoSuchInstance", "EndOfMibView"):
            continue
        out[name] = _val(val)
    return out, None


async def poll(dev: dict, timeout: float = 2.0) -> dict:
    snmp = dev["snmp"]
    auth = _auth(snmp)
    # the device address may be a hostname with a central host mapping
    target = await UdpTransportTarget.create((hostmap.resolve(dev["ip"]), int(snmp.get("port") or 161)),
                                             timeout=timeout, retries=1)
    oids = SYS | VENDOR.get(dev.get("vendor"), VENDOR["other"])
    data, err = await _get(auth, target, oids)
    if err:
        return {"reachable": False, "error": f"SNMP: {err}", "data": {}}
    n = min(int(data.get("if_number") or 0), 48)
    if n:
        ifs, err = await _get(auth, target, {f"oper{i}": IF_OPER + str(i) for i in range(1, n + 1)}
                              | {f"descr{i}": IF_DESCR + str(i) for i in range(1, n + 1)})
        if not err:
            down = [ifs.get(f"descr{i}", f"if{i}") for i in range(1, n + 1) if ifs.get(f"oper{i}") == 2]
            data["if_total"], data["if_down"], data["if_down_names"] = n, len(down), down[:10]
    if "sys_uptime" in data and isinstance(data["sys_uptime"], int):
        data["uptime_seconds"] = data.pop("sys_uptime") // 100
    if "mem_used" in data and "mem_free" in data:
        total = data["mem_used"] + data["mem_free"]
        data["mem_pct"] = round(100 * data.pop("mem_used") / total, 1) if total else None
        data.pop("mem_free", None)
    if "ha_mode" in data:
        data["ha_mode"] = HA_MODES.get(data["ha_mode"], data["ha_mode"])
    data.pop("if_number", None)
    return {"reachable": True, "error": None, "data": data}
