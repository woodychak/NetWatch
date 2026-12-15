"""Small Redfish service (subset of DSP0266) for simulated BMCs."""
import base64
import random

from aiohttp import web

from .state import DeviceState

MANAGER_IDS = {"idrac": "iDRAC.Embedded.1", "ilo": "1", "xcc": "1"}
STORAGE_IDS = {"idrac": "RAID.SL.3-1", "ilo": "DE00A000", "xcc": "RAID_Slot1"}
BMC_FW = {"idrac": "7.00.30.00", "ilo": "iLO 5 v3.04", "xcc": "TEI3C4M 7.40"}
RAID = {"idrac": "PERC H755 Front", "ilo": "HPE Smart Array P408i-a SR Gen10", "xcc": "ThinkSystem RAID 940-8i"}
BIOS = {"idrac": "2.21.2", "ilo": "U30 v2.90 (02/15/2024)", "xcc": "IVE180M-3.40"}

SYSTEM_IDS = {"idrac": "System.Embedded.1", "ilo": "1", "xcc": "1"}
CHASSIS_IDS = {"idrac": "System.Embedded.1", "ilo": "1", "xcc": "1"}


def build_app(st: DeviceState, vendor: str, model: str, username: str, password: str) -> web.Application:
    sid, cid = SYSTEM_IDS[st.profile], CHASSIS_IDS[st.profile]
    mid, stid = MANAGER_IDS[st.profile], STORAGE_IDS[st.profile]
    sys_path = f"/redfish/v1/Systems/{sid}"
    storage_path = f"{sys_path}/Storage/{stid}"
    serial = f"SIM{st.stable_id() % 10**7:07d}"
    from .profiles import service_tag
    expected = "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()

    @web.middleware
    async def guard(request, handler):
        if not st.online:
            # an offline BMC never answers; hold the connection until the client times out
            import asyncio
            await asyncio.sleep(60)
            raise web.HTTPServiceUnavailable()
        if request.path not in ("/redfish", "/redfish/v1", "/redfish/v1/") and \
                request.headers.get("Authorization") != expected:
            return web.json_response({"error": {"code": "Base.1.8.GeneralError", "message": "Unauthorized"}},
                                     status=401)
        return await handler(request)

    def health() -> str:
        return "Critical" if st.psu_failed or st.disk_failed else "OK"

    def storage_health() -> str:
        return "Critical" if st.disk_failed else "OK"

    async def root(_):
        return web.json_response({"@odata.id": "/redfish/v1", "RedfishVersion": "1.15.0", "Name": "Root Service",
                                  "Systems": {"@odata.id": "/redfish/v1/Systems"},
                                  "Chassis": {"@odata.id": "/redfish/v1/Chassis"},
                                  "Managers": {"@odata.id": "/redfish/v1/Managers"}, "Vendor": vendor})

    async def systems(_):
        return web.json_response({"Members": [{"@odata.id": f"/redfish/v1/Systems/{sid}"}], "Members@odata.count": 1})

    async def system(_):
        return web.json_response({
            "@odata.id": f"/redfish/v1/Systems/{sid}", "Id": sid, "Name": st.name, "HostName": st.name,
            "Manufacturer": vendor, "Model": model, "SerialNumber": serial,
            # Dell puts the service tag in SKU
            "SKU": service_tag(st) if st.profile == "idrac" else None,
            "BiosVersion": BIOS[st.profile],
            "PowerState": "On",
            "Status": {"State": "Enabled", "Health": health(), "HealthRollup": health()},
            "ProcessorSummary": {"Count": 2, "Model": "Intel Xeon Gold 6338",
                                 "Status": {"Health": "OK", "HealthRollup": "OK"}},
            "MemorySummary": {"TotalSystemMemoryGiB": 512, "Status": {"Health": "OK", "HealthRollup": "OK"}},
            "Storage": {"@odata.id": f"{sys_path}/Storage"},
        })

    async def storage_coll(_):
        return web.json_response({"Members": [{"@odata.id": storage_path}], "Members@odata.count": 1})

    async def storage(_):
        return web.json_response({
            "@odata.id": storage_path, "Id": stid, "Name": RAID[st.profile],
            "Status": {"State": "Enabled", "Health": storage_health(), "HealthRollup": storage_health()},
            "StorageControllers": [{"MemberId": "0", "Name": RAID[st.profile], "Model": RAID[st.profile],
                                    "FirmwareVersion": "52.26.0-5179",
                                    "Status": {"State": "Enabled", "Health": storage_health()}}],
            "Drives": [{"@odata.id": f"{storage_path}/Drives/Disk.{i}"} for i in range(4)],
            "Volumes": {"@odata.id": f"{storage_path}/Volumes"},
        })

    async def drive(r):
        i = int(r.match_info["n"])
        failed = st.disk_failed and i == 2
        return web.json_response({
            "@odata.id": f"{storage_path}/Drives/Disk.{i}", "Id": f"Disk.{i}", "Name": f"Physical Disk 0:1:{i}",
            "Model": "MZ7LH960HBJR0D3", "SerialNumber": f"S4{i}NNA0R{st.stable_id() % 10**5:05d}",
            "CapacityBytes": 960197124096, "MediaType": "SSD", "Protocol": "SATA",
            "Status": {"State": "Enabled", "Health": "Critical" if failed else "OK"},
        })

    async def volumes(_):
        return web.json_response({"Members": [{"@odata.id": f"{storage_path}/Volumes/Disk.Virtual.0"}],
                                  "Members@odata.count": 1})

    async def volume(_):
        return web.json_response({
            "@odata.id": f"{storage_path}/Volumes/Disk.Virtual.0", "Id": "Disk.Virtual.0", "Name": "Virtual Disk 0",
            "RAIDType": "RAID10", "CapacityBytes": 1919850381312,
            "Status": {"State": "Enabled", "Health": "Warning" if st.disk_failed else "OK"},
        })

    async def managers(_):
        return web.json_response({"Members": [{"@odata.id": f"/redfish/v1/Managers/{mid}"}], "Members@odata.count": 1})

    async def manager(_):
        return web.json_response({"@odata.id": f"/redfish/v1/Managers/{mid}", "Id": mid, "ManagerType": "BMC",
                                  "FirmwareVersion": BMC_FW[st.profile], "Status": {"Health": "OK"}})

    async def chassis_coll(_):
        return web.json_response({"Members": [{"@odata.id": f"/redfish/v1/Chassis/{cid}"}], "Members@odata.count": 1})

    async def chassis(_):
        return web.json_response({"@odata.id": f"/redfish/v1/Chassis/{cid}", "Id": cid, "ChassisType": "RackMount",
                                  "Status": {"State": "Enabled", "Health": health()},
                                  "Thermal": {"@odata.id": f"/redfish/v1/Chassis/{cid}/Thermal"},
                                  "Power": {"@odata.id": f"/redfish/v1/Chassis/{cid}/Power"}})

    async def thermal(_):
        t = st.temp()
        return web.json_response({
            "@odata.id": f"/redfish/v1/Chassis/{cid}/Thermal",
            "Temperatures": [
                {"Name": "System Board Inlet Temp", "ReadingCelsius": t - 14, "Status": {"Health": "OK"}},
                {"Name": "CPU1 Temp", "ReadingCelsius": t + 12, "Status": {"Health": "OK"}},
                {"Name": "CPU2 Temp", "ReadingCelsius": t + 10, "Status": {"Health": "OK"}},
            ],
            "Fans": [{"Name": f"Fan {i}", "Reading": int(7200 + random.uniform(-300, 300) + (1800 if st.psu_failed else 0)),
                      "ReadingUnits": "RPM", "Status": {"Health": "OK"}} for i in range(1, 5)],
        })

    async def power(_):
        return web.json_response({
            "@odata.id": f"/redfish/v1/Chassis/{cid}/Power",
            "PowerControl": [{"PowerConsumedWatts": int(410 + random.uniform(-40, 40))}],
            "Voltages": [{"Name": f"PS{i} Voltage {i}", "ReadingVolts": 0 if st.psu_failed and i == 2 else 230,
                          "Status": {"State": "Enabled", "Health": "Critical" if st.psu_failed and i == 2 else "OK"}}
                         for i in (1, 2)],
            "PowerSupplies": [
                {"Name": "PSU 1", "Status": {"State": "Enabled", "Health": "OK"}, "PowerCapacityWatts": 1100},
                {"Name": "PSU 2", "Status": {"State": "UnavailableOffline" if st.psu_failed else "Enabled",
                                             "Health": "Critical" if st.psu_failed else "OK"},
                 "PowerCapacityWatts": 1100},
            ],
        })

    app = web.Application(middlewares=[guard])
    app.add_routes([
        web.get("/redfish/v1", root), web.get("/redfish/v1/", root),
        web.get("/redfish/v1/Systems", systems), web.get(f"/redfish/v1/Systems/{sid}", system),
        web.get("/redfish/v1/Chassis", chassis_coll), web.get(f"/redfish/v1/Chassis/{cid}", chassis),
        web.get(f"/redfish/v1/Chassis/{cid}/Thermal", thermal), web.get(f"/redfish/v1/Chassis/{cid}/Power", power),
        web.get(f"{sys_path}/Storage", storage_coll), web.get(storage_path, storage),
        web.get(storage_path + "/Drives/Disk.{n}", drive), web.get(f"{storage_path}/Volumes", volumes),
        web.get(f"{storage_path}/Volumes/Disk.Virtual.0", volume),
        web.get("/redfish/v1/Managers", managers), web.get(f"/redfish/v1/Managers/{mid}", manager),
    ])
    return app
