"""Redfish health checks (Dell iDRAC, HPE iLO, Lenovo XCC), normalised like the SNMP profiles.

Every poll: system health / power / CPU + memory health rollups, chassis thermal and power.
Every DETAIL_SECONDS (cached in between): storage controllers, drives, volumes (RAID), BMC firmware.
Storage uses the DMTF Storage collection (iDRAC, XCC, iLO 5/6 with DMTF storage) and falls back to HPE's
Oem SmartStorage tree (iLO 4/5 Smart Array).

Dell iDRAC answers Storage/Drives/Volumes slowly (several seconds per request) and handles concurrent Basic
Auth requests badly, so requests are few and patient (TIMEOUT_SECONDS, MAX_CONCURRENT) and a failed or
partial detail refresh never fails the poll: the last good detail is kept and retried later.
"""
import asyncio
import logging
import time

import httpx

from .hostmap import hostmap

log = logging.getLogger("collector.redfish")

TIMEOUT_SECONDS = 20.0       # per HTTP request (iDRAC storage queries can take 10 s+)
MAX_CONCURRENT = 2           # concurrent Redfish requests per device
DETAIL_SECONDS = 300         # refresh storage / firmware detail this often
DETAIL_RETRY_SECONDS = 60    # after a failed or partial refresh, retry this soon (old detail kept meanwhile)
DETAIL_BUDGET_SECONDS = 150  # wall-clock limit for one detail refresh
_OPTIONAL_STATUS = (404, 405, 501)  # resource simply not implemented: not an error
MAX_DRIVES = 48
MAX_VOLUMES = 24
_detail: dict[int, tuple[float, dict]] = {}


def _health(obj: dict | None, rollup: bool = False) -> str | None:
    st = (obj or {}).get("Status") or {}
    return (st.get("HealthRollup") if rollup else None) or st.get("Health")


def _state(obj: dict | None) -> str | None:
    return ((obj or {}).get("Status") or {}).get("State")


def _absent(obj: dict | None) -> bool:
    return _state(obj) in ("Absent", "UnavailableOffline") and not _health(obj)


class Api:
    def __init__(self, client: httpx.AsyncClient, base: str, concurrency: int = MAX_CONCURRENT) -> None:
        self.client, self.base = client, base
        self.sem = asyncio.Semaphore(concurrency)
        self.errors = 0  # failed optional requests (timeouts, 5xx, bad JSON); 404 & co. do not count

    async def get(self, path: str) -> dict:
        async with self.sem:
            r = await self.client.get(self.base + path if path.startswith("/") else path)
        r.raise_for_status()
        return r.json()

    async def try_get(self, path: str | None) -> dict:
        if not path:
            return {}
        try:
            return await self.get(path)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in _OPTIONAL_STATUS:
                self.errors += 1
            return {}
        except (httpx.HTTPError, ValueError):
            self.errors += 1
            return {}

    async def members(self, path: str | None, limit: int = 32) -> list[dict]:
        coll = await self.try_get(path)
        ids = [m.get("@odata.id") for m in (coll.get("Members") or [])[:limit] if isinstance(m, dict)]
        return [d for d in await asyncio.gather(*(self.try_get(i) for i in ids if i)) if d]


def _link(obj: dict, *keys: str) -> str | None:
    for k in keys:
        v = obj.get(k)
        if isinstance(v, dict) and v.get("@odata.id"):
            return v["@odata.id"]
    return None


def _raid(vol: dict) -> str | None:
    if vol.get("RAIDType"):
        return str(vol["RAIDType"]).replace("RAID", "RAID ", 1)
    return {"NonRedundant": "RAID 0", "Mirrored": "RAID 1", "StripedWithParity": "RAID 5/6",
            "SpannedMirrors": "RAID 10", "SpannedStripesWithParity": "RAID 50/60"}.get(vol.get("VolumeType"))


async def _storage(api: Api, system: dict) -> dict:
    controllers, disks, volumes, rollups = [], [], [], []
    for st in await api.members(_link(system, "Storage"), limit=8):
        rollups.append(_health(st, rollup=True))
        ctrls = st.get("StorageControllers") or []
        if not ctrls and _link(st, "Controllers"):
            ctrls = await api.members(_link(st, "Controllers"), limit=8)
        for c in ctrls:
            controllers.append({"name": c.get("Name") or c.get("Model") or st.get("Name") or "Controller",
                                "health": _health(c), "state": _state(c), "model": c.get("Model"),
                                "firmware": c.get("FirmwareVersion")})
        drive_ids = [d.get("@odata.id") for d in (st.get("Drives") or []) if isinstance(d, dict)]
        room = MAX_DRIVES - len(disks)
        for d in await asyncio.gather(*(api.try_get(i) for i in drive_ids[:max(0, room)])):
            if d and not _absent(d):
                disks.append({"name": d.get("Name") or d.get("Id"), "health": _health(d), "state": _state(d),
                              "model": d.get("Model"), "serial": d.get("SerialNumber"),
                              "size_bytes": d.get("CapacityBytes"), "media": d.get("MediaType")})
        for v in await api.members(_link(st, "Volumes"), limit=MAX_VOLUMES - len(volumes)):
            volumes.append({"name": v.get("Name") or v.get("Id"), "health": _health(v), "state": _state(v),
                            "raid": _raid(v), "size_bytes": v.get("CapacityBytes")})
    if not (controllers or disks) and (system.get("Manufacturer") or "").upper().startswith(("HP", "HEWLETT")):
        await _hpe_smart_storage(api, system, controllers, disks, volumes)
    out: dict = {}
    for k, v in (("controllers", controllers), ("disks", disks), ("volumes", volumes)):
        if v:
            out[k] = [{kk: vv for kk, vv in i.items() if vv is not None} for i in v]
    rollups = [r for r in rollups if r]
    if rollups:
        out["storage_health"] = max(rollups, key=lambda h: {"OK": 1, "Warning": 2, "Critical": 3}.get(h, 0))
    return out


async def _hpe_smart_storage(api: Api, system: dict, controllers: list, disks: list, volumes: list) -> None:
    oem = (system.get("Oem") or {})
    links = ((oem.get("Hpe") or oem.get("Hp") or {}).get("Links") or {})
    smart = _link(links, "SmartStorage")
    if not smart:
        return
    root = await api.try_get(smart)
    for c in await api.members(_link(root.get("Links") or {}, "ArrayControllers") or smart + "/ArrayControllers", 8):
        controllers.append({"name": c.get("Model") or c.get("Location") or "Smart Array", "health": _health(c),
                            "state": _state(c), "model": c.get("Model"),
                            "firmware": ((c.get("FirmwareVersion") or {}).get("Current") or {}).get("VersionString")})
        cl = c.get("Links") or {}
        for d in await api.members(_link(cl, "PhysicalDrives"), limit=MAX_DRIVES - len(disks)):
            disks.append({"name": d.get("Location") or d.get("Id"), "health": _health(d), "state": _state(d),
                          "model": d.get("Model"), "serial": d.get("SerialNumber"),
                          "size_bytes": (d.get("CapacityMiB") or 0) * 1024 * 1024 or None, "media": d.get("MediaType")})
        for v in await api.members(_link(cl, "LogicalDrives"), limit=MAX_VOLUMES - len(volumes)):
            volumes.append({"name": v.get("LogicalDriveName") or f"Logical drive {v.get('LogicalDriveNumber', '')}",
                            "health": _health(v), "state": _state(v),
                            "raid": f"RAID {v['Raid']}" if v.get("Raid") else None,
                            "size_bytes": (v.get("CapacityMiB") or 0) * 1024 * 1024 or None})


async def _details(api: Api, system: dict) -> dict:
    out = await _storage(api, system)
    managers = await api.members("/redfish/v1/Managers", limit=1)
    if managers and managers[0].get("FirmwareVersion"):
        out["firmware"] = managers[0]["FirmwareVersion"]
    return out


async def _cached_details(api: Api, system: dict, key) -> dict:
    """Storage / firmware detail, refreshed every DETAIL_SECONDS. Never raises: once /Systems answered, a slow or
    failing detail refresh must not make the whole Redfish poll (and so the device) look unreachable. On a failed
    or partial refresh the previous complete detail is kept and the refresh retried after DETAIL_RETRY_SECONDS."""
    now = time.monotonic()
    hit = _detail.get(key)
    if hit and now - hit[0] < DETAIL_SECONDS:
        return hit[1]
    prev = hit[1] if hit else None
    errors = api.errors
    try:
        detail = await asyncio.wait_for(_details(api, system), DETAIL_BUDGET_SECONDS)
    except Exception as exc:  # noqa: BLE001 - detail is best effort
        log.warning("Redfish detail refresh failed for device %s: %s %s", key, type(exc).__name__, exc)
        detail = None
    retry_at = now - DETAIL_SECONDS + DETAIL_RETRY_SECONDS  # stamp so the cache expires in DETAIL_RETRY_SECONDS
    if detail is not None and api.errors == errors:
        _detail[key] = (time.monotonic(), detail)
        return detail
    if detail is not None:
        log.info("Redfish detail refresh for device %s incomplete (%d failed requests)", key, api.errors - errors)
    keep = prev if prev else (detail or {})
    _detail[key] = (retry_at, keep)
    return keep


async def poll(dev: dict, timeout: float = TIMEOUT_SECONDS) -> dict:
    rf = dev["redfish"]
    base = rf["url"].rstrip("/")
    auth = (rf.get("username") or "", rf.get("password") or "")
    try:
        async with httpx.AsyncClient(auth=auth, timeout=timeout,
                                     **hostmap.client_kwargs(verify=bool(rf.get("verify_tls")))) as client:
            api = Api(client, base)
            systems = (await api.get("/redfish/v1/Systems")).get("Members") or []
            chassis_list = (await api.get("/redfish/v1/Chassis")).get("Members") or []
            sys_path = systems[0]["@odata.id"] if systems else None
            chassis_path = chassis_list[0]["@odata.id"] if chassis_list else None
            system = await api.get(sys_path) if sys_path else {}
            manufacturer = system.get("Manufacturer") or ""
            proc, mem = system.get("ProcessorSummary") or {}, system.get("MemorySummary") or {}
            data = {
                "manufacturer": manufacturer, "model": system.get("Model"),
                "serial": system.get("SerialNumber"),
                # Dell reports the service tag as SKU
                "service_tag": system.get("SKU") if "dell" in manufacturer.lower() else None,
                "bios_version": system.get("BiosVersion"),
                "power_state": system.get("PowerState"),
                "health": _health(system, rollup=True),
                "cpu_count": proc.get("Count"), "cpu_model": proc.get("Model"), "cpu_health": _health(proc, True),
                "memory_gib": mem.get("TotalSystemMemoryGiB"), "memory_health": _health(mem, True),
            }
            if chassis_path:
                thermal = await api.try_get(chassis_path + "/Thermal")
                temps = [t for t in thermal.get("Temperatures", []) if t.get("ReadingCelsius") is not None]
                data["temperatures"] = [{"name": t.get("Name"), "c": t["ReadingCelsius"], "health": _health(t)}
                                        for t in temps]
                if temps:
                    data["temp_c"] = max(t["ReadingCelsius"] for t in temps)
                data["fans"] = [{"name": f.get("Name") or f.get("FanName"), "rpm": f.get("Reading"), "health": _health(f)}
                                for f in thermal.get("Fans", []) if not _absent(f)]
                power = await api.try_get(chassis_path + "/Power")
                data["psus"] = [{"name": p.get("Name"), "health": _health(p), "state": _state(p),
                                 "watts": p.get("PowerOutputWatts") or p.get("LastPowerOutputWatts")}
                                for p in power.get("PowerSupplies", []) if not _absent(p)]
                data["voltages"] = [{"name": v.get("Name"), "volts": v.get("ReadingVolts"), "health": _health(v)}
                                    for v in power.get("Voltages", []) if _health(v)][:64]
                ctl = power.get("PowerControl") or [{}]
                data["power_watts"] = ctl[0].get("PowerConsumedWatts")
            data.update(await _cached_details(api, system, dev.get("id", 0)))
            data = {k: ([{kk: vv for kk, vv in i.items() if vv is not None} for i in v] if isinstance(v, list) else v)
                    for k, v in data.items() if v is not None and v != []}
        return {"reachable": True, "error": None, "data": data}
    except httpx.HTTPStatusError as exc:
        return {"reachable": False, "error": f"Redfish HTTP {exc.response.status_code}", "data": {}}
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        return {"reachable": False, "error": f"Redfish: {type(exc).__name__} {exc}"[:300], "data": {}}
