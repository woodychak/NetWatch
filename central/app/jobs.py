"""Background jobs: agent liveness, stale devices, log retention."""
import asyncio
import logging
from datetime import timedelta

from sqlalchemy import select

from . import clickhouse
from . import db as dbmod
from .config import get_settings
from .models import Agent, Device, Site, Tenant, utcnow
from .realtime import hub
from .status import set_status

log = logging.getLogger("netwatch.jobs")


async def liveness_once() -> None:
    s = get_settings()
    now = utcnow()
    async with dbmod.SessionLocal() as db:
        agents = (await db.execute(select(Agent).where(Agent.status == "online"))).scalars().all()
        for a in agents:
            if a.last_heartbeat and now - a.last_heartbeat > timedelta(seconds=s.agent_offline_seconds):
                a.status = "offline"
                site = await db.get(Site, a.site_id)
                log.warning("agent %s (%s) offline", a.id, a.name)
                hub.publish("agent", {"id": a.id, "site_id": a.site_id, "status": "offline"},
                            tenant_id=site.tenant_id)
                for dev in (await db.execute(select(Device).where(Device.site_id == a.site_id))).scalars():
                    await set_status(db, site, dev, "unknown", "collector offline")
                try:
                    from .alerting import engine

                    await engine.on_agent_offline(db, site, a)
                except ImportError:
                    pass
        # polled devices whose results stopped arriving although the collector is alive
        stale = now - timedelta(seconds=s.device_stale_seconds)
        rows = (await db.execute(select(Device, Site).join(Site).where(
            (Device.poll_snmp | Device.poll_redfish), Device.last_poll < stale,
            Device.status.in_(["up", "degraded"])))).all()
        for dev, site in rows:
            await set_status(db, site, dev, "unknown", "no recent poll results")
        from .webmon import mark_stale

        await mark_stale(db)
        await db.commit()


async def retention_once() -> None:
    async with dbmod.SessionLocal() as db:
        tenants = (await db.execute(select(Tenant))).scalars().all()
    for t in tenants:
        for table in ("logs", "url_checks"):
            try:
                await clickhouse.command(
                    f"ALTER TABLE {table} DELETE WHERE tenant_id = {{t:UInt32}} "
                    f"AND ts < now() - toIntervalDay({{d:UInt32}})", {"t": t.id, "d": t.retention_days})
            except Exception as exc:  # noqa: BLE001
                log.warning("retention cleanup failed for tenant %s/%s: %s", t.id, table, exc)


async def _loop(fn, interval: float, initial_delay: float = 5) -> None:
    await asyncio.sleep(initial_delay)
    while True:
        try:
            await fn()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("job %s failed", fn.__name__)
        await asyncio.sleep(interval)


def start() -> list[asyncio.Task]:
    s = get_settings()
    return [
        asyncio.create_task(_loop(liveness_once, 10)),
        asyncio.create_task(_loop(retention_once, s.retention_interval_seconds, 60)),
    ]
