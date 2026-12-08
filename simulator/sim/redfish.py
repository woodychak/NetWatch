"""Small Redfish service (subset of DSP0266) for simulated BMCs."""
import base64
import random

from aiohttp import web

from .state import DeviceState

SYSTEM_IDS = {"idrac": "System.Embedded.1", "ilo": "1", "xcc": "1"}
CHASSIS_IDS = {"idrac": "System.Embedded.1", "ilo": "1", "xcc": "1"}


def build_app(st: DeviceState, vendor: str, model: str, username: str, password: str) -> web.Application:
    sid, cid = SYSTEM_IDS[st.profile], CHASSIS_IDS[st.profile]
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
        return "Critical" if st.psu_failed else "OK"

    async def root(_):
        return web.json_response({"@odata.id": "/redfish/v1", "RedfishVersion": "1.15.0", "Name": "Root Service",
                                  "Systems": {"@odata.id": "/redfish/v1/Systems"},
                                  "Chassis": {"@odata.id": "/redfish/v1/Chassis"}, "Vendor": vendor})

    async def systems(_):
        return web.json_response({"Members": [{"@odata.id": f"/redfish/v1/Systems/{sid}"}], "Members@odata.count": 1})

    async def system(_):
        return web.json_response({
            "@odata.id": f"/redfish/v1/Systems/{sid}", "Id": sid, "Name": st.name, "HostName": st.name,
            "Manufacturer": vendor, "Model": model, "SerialNumber": f"SIM{abs(hash(st.name)) % 10**7:07d}",
            "PowerState": "On",
            "Status": {"State": "Enabled", "Health": health(), "HealthRollup": health()},
            "ProcessorSummary": {"Count": 2, "Model": "Intel Xeon Gold 6338", "Status": {"Health": "OK"}},
            "MemorySummary": {"TotalSystemMemoryGiB": 512, "Status": {"Health": "OK"}},
        })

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
    ])
    return app
