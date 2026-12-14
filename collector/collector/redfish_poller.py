"""Redfish health checks (Dell iDRAC, HPE iLO, Lenovo XCC)."""
import httpx

from .hostmap import hostmap


async def _get(client: httpx.AsyncClient, base: str, path: str) -> dict:
    r = await client.get(base + path)
    r.raise_for_status()
    return r.json()


async def _first_member(client, base, collection: str) -> str | None:
    data = await _get(client, base, collection)
    members = data.get("Members") or []
    return members[0]["@odata.id"] if members else None


async def poll(dev: dict, timeout: float = 8.0) -> dict:
    rf = dev["redfish"]
    base = rf["url"].rstrip("/")
    auth = (rf.get("username") or "", rf.get("password") or "")
    try:
        async with httpx.AsyncClient(auth=auth, timeout=timeout,
                                     **hostmap.client_kwargs(verify=bool(rf.get("verify_tls")))) as client:
            sys_path = await _first_member(client, base, "/redfish/v1/Systems")
            chassis_path = await _first_member(client, base, "/redfish/v1/Chassis")
            system = await _get(client, base, sys_path) if sys_path else {}
            data = {
                "manufacturer": system.get("Manufacturer"),
                "model": system.get("Model"),
                "serial": system.get("SerialNumber"),
                "power_state": system.get("PowerState"),
                "health": (system.get("Status") or {}).get("HealthRollup") or (system.get("Status") or {}).get("Health"),
                "cpu_count": (system.get("ProcessorSummary") or {}).get("Count"),
                "memory_gib": (system.get("MemorySummary") or {}).get("TotalSystemMemoryGiB"),
            }
            if chassis_path:
                thermal = await _get(client, base, chassis_path + "/Thermal")
                temps = [t for t in thermal.get("Temperatures", []) if t.get("ReadingCelsius") is not None]
                data["temperatures"] = [{"name": t.get("Name"), "c": t["ReadingCelsius"],
                                         "health": (t.get("Status") or {}).get("Health")} for t in temps]
                if temps:
                    data["temp_c"] = max(t["ReadingCelsius"] for t in temps)
                data["fans"] = [{"name": f.get("Name"), "rpm": f.get("Reading"),
                                 "health": (f.get("Status") or {}).get("Health")} for f in thermal.get("Fans", [])]
                power = await _get(client, base, chassis_path + "/Power")
                data["psus"] = [{"name": p.get("Name"), "health": (p.get("Status") or {}).get("Health"),
                                 "state": (p.get("Status") or {}).get("State")}
                                for p in power.get("PowerSupplies", [])]
                ctl = power.get("PowerControl") or [{}]
                data["power_watts"] = ctl[0].get("PowerConsumedWatts")
        return {"reachable": True, "error": None, "data": data}
    except httpx.HTTPStatusError as exc:
        return {"reachable": False, "error": f"Redfish HTTP {exc.response.status_code}", "data": {}}
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        return {"reachable": False, "error": f"Redfish: {type(exc).__name__} {exc}"[:300], "data": {}}
