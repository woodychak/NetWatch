"""Simulated network device: SNMP agent and/or Redfish BMC plus a syslog source with fault injection."""
import asyncio
import logging
import os
import random
import time

from aiohttp import web

from . import snmp_agent
from .profiles import BMC, PROFILES
from .redfish import build_app
from .state import DeviceState
from .syslog_sender import SyslogSender

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("sim")
env = os.environ.get


async def main() -> None:
    profile = env("DEVICE_PROFILE", "cisco_switch")
    name = env("DEVICE_NAME", profile)
    model = env("DEVICE_MODEL", "Simulated")
    spec = PROFILES[profile]
    st = DeviceState(name, profile)
    sender = SyslogSender(env("COLLECTOR_HOST", "collector-hk"), int(env("SYSLOG_PORT", "5514")),
                          env("SYSLOG_PROTO", "udp"), env("SYSLOG_CA", "/certs/ca.crt"))
    log_every = float(env("LOG_EVERY_SECONDS", "5"))
    fault_every = float(env("FAULT_EVERY_SECONDS", "600"))
    first_fault = float(env("FIRST_FAULT_AFTER_SECONDS", "180"))
    outage_every = float(env("OUTAGE_EVERY_SECONDS", "0"))
    outage_for = float(env("OUTAGE_DURATION_SECONDS", "180"))

    def send(line: str) -> None:
        if st.online:
            sender.send(line)

    tasks = [asyncio.create_task(sender.run())]
    if spec["mib"]:
        await snmp_agent.serve(spec["mib"](st, model), env("SNMP_COMMUNITY", "public-sim"), lambda: st.online,
                               int(env("SNMP_PORT", "161")))

    async def fault_now() -> None:
        log.warning("injecting %s fault", profile)
        await spec["fault"](st, send, asyncio.sleep)

    # control API (container-local) + Redfish
    async def ctl_status(_):
        return web.json_response({"name": name, "profile": profile, "online": st.online, "psu_failed": st.psu_failed,
                                  "disk_failed": st.disk_failed, "on_battery": st.on_battery,
                                  "if_down": sorted(st.if_down), "ha_primary": st.ha_primary,
                                  "syslog_sent": sender.sent})

    async def ctl_offline(r):
        st.online = False
        log.warning("device set OFFLINE via control API")
        return await ctl_status(r)

    async def ctl_online(r):
        st.online = True
        log.warning("device set ONLINE via control API")
        return await ctl_status(r)

    async def ctl_fault(r):
        asyncio.create_task(fault_now())
        return await ctl_status(r)

    def toggle(attr: str, value: bool):
        async def handler(r):
            setattr(st, attr, value)
            if attr == "on_battery" and value:
                st.battery_started = time.time()
            log.warning("%s set to %s via control API", attr, value)
            return await ctl_status(r)
        return handler

    ctl = web.Application()
    ctl.add_routes([web.get("/sim/status", ctl_status), web.post("/sim/offline", ctl_offline),
                    web.post("/sim/online", ctl_online), web.post("/sim/fault", ctl_fault),
                    # deterministic component faults (no auto-recovery) for tests
                    web.post("/sim/psu-fail", toggle("psu_failed", True)), web.post("/sim/psu-ok", toggle("psu_failed", False)),
                    web.post("/sim/disk-fail", toggle("disk_failed", True)),
                    web.post("/sim/disk-ok", toggle("disk_failed", False)),
                    web.post("/sim/on-battery", toggle("on_battery", True)),
                    web.post("/sim/on-mains", toggle("on_battery", False))])
    runners = []
    r = web.AppRunner(ctl)
    await r.setup()
    await web.TCPSite(r, "127.0.0.1", 9100).start()
    runners.append(r)
    if spec["redfish"]:
        app = build_app(st, BMC[profile]["vendor"], model, env("REDFISH_USER", "root"), env("REDFISH_PASSWORD", "calvin-sim"))
        rr = web.AppRunner(app, access_log=None)
        await rr.setup()
        await web.TCPSite(rr, "0.0.0.0", int(env("REDFISH_PORT", "8000"))).start()
        runners.append(rr)
        log.info("Redfish service on tcp/%s", env("REDFISH_PORT", "8000"))

    async def chatter():
        await asyncio.sleep(random.uniform(1, 4))
        while True:
            send(spec["chatter"](st))
            await asyncio.sleep(random.uniform(0.4, 1.6) * log_every)

    async def faults():
        await asyncio.sleep(first_fault + random.uniform(0, 30))
        while True:
            await fault_now()
            await asyncio.sleep(fault_every * random.uniform(0.8, 1.2))

    async def outages():
        await asyncio.sleep(outage_every)
        while True:
            log.warning("simulated outage for %.0fs", outage_for)
            st.online = False
            await asyncio.sleep(outage_for)
            st.online = True
            log.warning("simulated outage over")
            await asyncio.sleep(outage_every)

    tasks += [asyncio.create_task(chatter())]
    if fault_every > 0:
        tasks.append(asyncio.create_task(faults()))
    if outage_every > 0:
        tasks.append(asyncio.create_task(outages()))
    log.info("simulating %s '%s' (%s), syslog -> %s://%s:%d", profile, name, model, sender.proto, sender.host,
             sender.port)
    await asyncio.gather(*tasks)


if __name__ == "__main__":
    asyncio.run(main())
