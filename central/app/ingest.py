"""Processing of data uploaded by collectors."""
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import clickhouse
from .models import Agent, Device, Site, utcnow
from .realtime import hub
from .schemas import IngestIn

log = logging.getLogger("netwatch.ingest")

SEVERITY_NAMES = ["emerg", "alert", "crit", "err", "warning", "notice", "info", "debug"]


async def process(db: AsyncSession, agent: Agent, site: Site, body: IngestIn) -> dict:
    devices = (await db.execute(select(Device).where(Device.site_id == site.id))).scalars().all()
    by_ip = {d.ip: d for d in devices}
    by_id = {d.id: d for d in devices}
    result = {"logs": 0, "metrics": 0, "url_checks": 0}
    if body.logs:
        result["logs"] = await process_logs(db, agent, site, body, by_ip)
    if body.metrics:
        from .status import process_metrics

        result["metrics"] = await process_metrics(db, site, body.metrics, by_id)
    if body.url_checks:
        from .webmon import process_url_checks

        result["url_checks"] = await process_url_checks(db, site, body.url_checks)
    await db.commit()
    return result


async def process_logs(db: AsyncSession, agent: Agent, site: Site, body: IngestIn, by_ip: dict) -> int:
    rows, events = [], []
    now = utcnow()
    for item in body.logs:
        dev = by_ip.get(item.source_ip)
        if dev is not None:
            dev.last_seen = now
        ts = clickhouse.utc_naive(item.ts)
        rows.append([ts, site.tenant_id, site.id, dev.id if dev else 0, agent.id, item.source_ip,
                     item.hostname[:255], item.app_name[:128], item.facility, item.severity,
                     item.message[:16384], item.raw[:16384], item.transport, item.device_time[:64]])
        events.append({
            "ts": ts.isoformat(), "tenant_id": site.tenant_id, "site_id": site.id, "site_name": site.name,
            "device_id": dev.id if dev else None, "device_name": dev.name if dev else None,
            "source_ip": item.source_ip, "hostname": item.hostname, "app_name": item.app_name,
            "severity": item.severity, "severity_name": SEVERITY_NAMES[item.severity], "message": item.message,
        })
    await clickhouse.insert_logs(rows)
    hub.publish("logs", events[-50:], tenant_id=site.tenant_id)
    try:
        from .alerting import engine

        await engine.on_logs(db, site, events)
    except ImportError:  # alerting module not installed yet
        pass
    return len(rows)
