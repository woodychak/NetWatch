"""SNMP v2c / v3 polling (pysnmp asyncio) with vendor profiles (see snmp_profiles)."""
import logging
import time

from pysnmp.hlapi.v3arch.asyncio import (CommunityData, ContextData, ObjectIdentity, ObjectType, SnmpEngine,
                                         UdpTransportTarget, UsmUserData, bulk_cmd, get_cmd, usmAesCfb128Protocol,
                                         usmDESPrivProtocol, usmHMAC192SHA256AuthProtocol, usmHMACMD5AuthProtocol,
                                         usmHMACSHAAuthProtocol, usmNoAuthProtocol, usmNoPrivProtocol)

from . import snmp_profiles as sp
from .hostmap import hostmap

log = logging.getLogger("collector.snmp")

SYS = {
    "sys_descr": "1.3.6.1.2.1.1.1.0",
    "sys_object_id": "1.3.6.1.2.1.1.2.0",
    "sys_uptime": "1.3.6.1.2.1.1.3.0",
    "sys_name": "1.3.6.1.2.1.1.5.0",
    "if_number": "1.3.6.1.2.1.2.1.0",
}
IF_OPER = "1.3.6.1.2.1.2.2.1.8."
IF_DESCR = "1.3.6.1.2.1.2.2.1.2."
AUTH = {"SHA": usmHMACSHAAuthProtocol, "MD5": usmHMACMD5AuthProtocol, "SHA256": usmHMAC192SHA256AuthProtocol}
PRIV = {"AES": usmAesCfb128Protocol, "DES": usmDESPrivProtocol}
GET_CHUNK = 16
BULK_REPS = 20
POLL_BUDGET_SECONDS = 20.0
_MISSING = ("NoSuchObject", "NoSuchInstance", "EndOfMibView")

_engine: SnmpEngine | None = None
# per device: detected profile + static table cache (entity inventory)
_state: dict[int, dict] = {}


def engine() -> SnmpEngine:
    global _engine
    if _engine is None:
        _engine = SnmpEngine()
    return _engine


def auth_data(snmp: dict):
    """v3: authPriv / authNoPriv / noAuthNoPriv from what is configured; v2c otherwise."""
    if snmp.get("version") == "3" and snmp.get("v3"):
        v3 = snmp["v3"]
        auth_key, priv_key = v3.get("auth_key") or None, v3.get("priv_key") or None
        priv_proto = (v3.get("priv_protocol") or "AES").upper()
        if not auth_key:
            return UsmUserData(v3["username"], authProtocol=usmNoAuthProtocol, privProtocol=usmNoPrivProtocol)
        use_priv = priv_key and priv_proto != "NONE"
        return UsmUserData(v3["username"], authKey=auth_key, privKey=priv_key if use_priv else None,
                           authProtocol=AUTH.get((v3.get("auth_protocol") or "SHA").upper(), usmHMACSHAAuthProtocol),
                           privProtocol=PRIV.get(priv_proto, usmAesCfb128Protocol) if use_priv else usmNoPrivProtocol)
    return CommunityData(snmp.get("community") or "public", mpModel=1)


def _val(v):
    if v.__class__.__name__ == "ObjectIdentifier":
        return str(v)
    s = v.prettyPrint()
    try:
        return int(s)
    except ValueError:
        return s


class Client:
    """get / walk on one device, as used by snmp_profiles.collect."""

    def __init__(self, auth, target) -> None:
        self.auth, self.target = auth, target
        self.requests = 0

    async def _get_chunk(self, oids: list[str]) -> dict:
        self.requests += 1
        err_ind, err_status, err_idx, var_binds = await get_cmd(
            engine(), self.auth, self.target, ContextData(), *[ObjectType(ObjectIdentity(o)) for o in oids],
            lookupMib=False)
        if err_ind:
            raise sp.SnmpError(str(err_ind))
        if err_status:
            if len(oids) == 1:
                return {}
            out = {}  # an agent rejecting the whole PDU: ask one by one
            for o in oids:
                out.update(await self._get_chunk([o]))
            return out
        return {o: _val(val) for o, (_, val) in zip(oids, var_binds) if val.__class__.__name__ not in _MISSING}

    async def get(self, oids: list[str]) -> dict:
        out = {}
        for i in range(0, len(oids), GET_CHUNK):
            out.update(await self._get_chunk(oids[i:i + GET_CHUNK]))
        return out

    async def walk(self, base: str, columns: dict[str, int], max_rows: int = 512) -> dict[str, dict]:
        """Walk several columns of one table together with GETBULK (like snmptable)."""
        names = list(columns)
        roots = [f"{base}.{columns[n]}" for n in names]
        cur = list(roots)
        active = list(range(len(names)))
        rows: dict[str, dict] = {}
        reps = BULK_REPS
        while active and len(rows) <= max_rows:
            self.requests += 1
            err_ind, err_status, _, var_binds = await bulk_cmd(
                engine(), self.auth, self.target, ContextData(), 0, reps,
                *[ObjectType(ObjectIdentity(cur[k])) for k in active], lookupMib=False)
            if err_ind:
                raise sp.SnmpError(str(err_ind))
            if err_status:
                if str(err_status.prettyPrint()) == "tooBig" and reps > 2:
                    reps //= 2
                    continue
                raise sp.SnmpError(err_status.prettyPrint())
            n, done, progressed = len(active), set(), False
            for j, (name, val) in enumerate(var_binds):
                k = active[j % n]
                if k in done:
                    continue
                oid = str(name)
                prefix = roots[k] + "."
                if val.__class__.__name__ in _MISSING or not oid.startswith(prefix) or \
                        sp._key(oid) <= sp._key(cur[k]):
                    done.add(k)
                    continue
                rows.setdefault(oid[len(prefix):], {})[names[k]] = _val(val)
                cur[k], progressed = oid, True
            active = [k for k in active if k not in done]
            if not progressed:
                break
        return rows


async def poll(dev: dict, timeout: float = 2.0) -> dict:
    snmp = dev["snmp"]
    # the device address may be a hostname with a central host mapping
    target = await UdpTransportTarget.create((hostmap.resolve(dev["ip"]), int(snmp.get("port") or 161)),
                                             timeout=timeout, retries=1)
    client = Client(auth_data(snmp), target)
    vendor = (dev.get("vendor") or "other").lower()
    st = _state.setdefault(dev.get("id", 0), {"tables": {}})
    first = dict(SYS)
    if st.get("vendor") != vendor or "profile" not in st:
        first.update({f"probe:{k}": oid for k, oid in sp.PROBES.items()})
    try:
        got = await client.get(list(first.values()))
    except sp.SnmpError as exc:
        return {"reachable": False, "error": f"SNMP: {exc}", "data": {}}
    by_name = {name: got[oid] for name, oid in first.items() if oid in got}
    data = {k: v for k, v in by_name.items() if not k.startswith("probe:")}
    sys_oid = str(data.get("sys_object_id") or "")
    if st.get("vendor") != vendor or st.get("sys_oid") != sys_oid or "profile" not in st:
        probes = {k[6:]: v for k, v in by_name.items() if k.startswith("probe:")}
        profile = sp.profile_for(vendor, sys_oid, str(data.get("sys_descr") or ""), probes)
        st.update(vendor=vendor, sys_oid=sys_oid, profile=profile.key, tables={})
        log.info("%s: SNMP profile %s (vendor %s, sysObjectID %s)", dev.get("name"), profile.key, vendor,
                 sys_oid or "-")
    profile = sp.BY_KEY[st["profile"]]
    started = time.monotonic()
    data.update(await sp.collect(client, profile, st["tables"], deadline=started + POLL_BUDGET_SECONDS))
    try:
        await _interfaces(client, data)
    except sp.SnmpError:
        pass
    if "sys_uptime" in data and isinstance(data["sys_uptime"], int):
        data["uptime_seconds"] = data.pop("sys_uptime") // 100
    data.pop("if_number", None)
    data.update(profile=profile.key, profile_label=profile.label, vendor_detected=profile.vendor,
                vendor_auto=vendor == "auto", poll_ms=int((time.monotonic() - started) * 1000),
                snmp_requests=client.requests)
    return {"reachable": True, "error": None, "data": data}


async def _interfaces(client: Client, data: dict) -> None:
    n = min(int(data.get("if_number") or 0), 48)
    if not n:
        return
    ifs = await client.get([IF_OPER + str(i) for i in range(1, n + 1)] + [IF_DESCR + str(i) for i in range(1, n + 1)])
    down = [ifs.get(IF_DESCR + str(i), f"if{i}") for i in range(1, n + 1) if ifs.get(IF_OPER + str(i)) == 2]
    data["if_total"], data["if_down"], data["if_down_names"] = n, len(down), down[:10]
