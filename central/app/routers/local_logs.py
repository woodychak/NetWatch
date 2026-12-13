"""Live search of the logs a local-only site keeps on its collector.

The rows travel collector -> central memory -> this HTTP response and are then discarded: nothing is
written to ClickHouse or Postgres. Only an audit entry (who, site, filters, row count) is stored.
"""
import logging
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit
from ..config import get_settings
from ..db import get_db
from ..ingest import SEVERITY_NAMES
from ..models import Agent, Device, Site, Tenant, User
from ..remote_logs import broker
from ..schemas import LocalLogQueryIn
from ..security import current_user, ensure_tenant

log = logging.getLogger("netwatch.local_logs")
router = APIRouter(prefix="/api/sites", tags=["local-logs"])


def _timeout() -> float:
    return get_settings().local_log_query_timeout


@router.post("/{site_id}/local-logs/query")
async def query_local_logs(site_id: int, body: LocalLogQueryIn, request: Request,
                           user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    site = await db.get(Site, site_id)
    if site is None:
        raise HTTPException(404, "Not found")
    ensure_tenant(user, site.tenant_id)
    tenant = await db.get(Tenant, site.tenant_id)
    site_name, tenant_name = site.name, tenant.name if tenant else ""
    effective = site.effective_upload_logs(tenant)
    agents = {a.id: a.name for a in (await db.execute(
        select(Agent).where(Agent.site_id == site_id, Agent.status == "online"))).scalars().all()}
    devices = {ip: name for ip, name in (await db.execute(
        select(Device.ip, Device.name).where(Device.site_id == site_id))).all()}
    filters = {"q": body.q.strip(), "ip": body.ip.strip(), "since_minutes": body.since_minutes,
               "from": body.start.isoformat() if body.start else None,
               "to": body.end.isoformat() if body.end else None,
               "max_severity": body.max_severity, "limit": body.limit}

    async def record(outcome: str, rows: int, answered: list[int]) -> None:
        # audit: who searched what where and how many rows came back - never the log content
        await audit.record(db, "logs.local_query", user=user, target_type="site", target_id=site_id,
                           detail={"site": f"{tenant_name} / {site_name}", "filters": filters, "outcome": outcome,
                                   "row_count": rows, "agents": sorted(agents), "answered": answered},
                           request=request)

    if not agents:
        await record("no_online_collector", 0, [])
        raise HTTPException(409, f"No online collector for {site_name}: the logs kept on the collector cannot be "
                                 "searched until it reconnects.")
    await db.commit()  # don't hold a DB connection while waiting for the collector

    t0 = time.monotonic()
    q = broker.create(site_id, filters, agents)
    try:
        await broker.wait_result(q, _timeout())
        results = dict(q.results)
    finally:
        broker.discard(q)
    elapsed_ms = round((time.monotonic() - t0) * 1000)

    rows, agent_out, errors = [], [], []
    for aid, name in sorted(agents.items()):
        res = results.get(aid)
        if res is None:
            hint = ("it may be busy or its connection to central dropped" if broker.polling(aid) else
                    "it is not polling for searches - it may be offline or running a collector version "
                    "older than remote log search (update it with docker compose pull && docker compose up -d)")
            agent_out.append({"id": aid, "name": name, "status": "timeout", "error": hint})
            errors.append(f"{name} did not answer within {_timeout():.0f} s: {hint}")
            continue
        if res.get("error"):
            agent_out.append({"id": aid, "name": name, "status": "error", "error": res["error"]})
            errors.append(f"{name}: {res['error']}")
            continue
        agent_out.append({"id": aid, "name": name, "status": "ok", "rows": len(res["rows"]),
                          "total": res.get("total", 0), "total_capped": res.get("total_capped", False),
                          "truncated": res.get("truncated", False), "store_rows": res.get("store_rows"),
                          "oldest": res.get("oldest")})
        for r in res["rows"]:
            sev = r.get("severity")
            rows.append({**r, "agent_name": name, "device_name": devices.get(r.get("source_ip") or ""),
                         "severity_name": SEVERITY_NAMES[sev] if isinstance(sev, int) and 0 <= sev < 8 else ""})

    answered = [a["id"] for a in agent_out if a["status"] == "ok"]
    rows.sort(key=lambda r: r.get("ts") or "", reverse=True)
    rows = rows[:body.limit]
    await record("ok" if not errors else ("partial" if answered else "failed"), len(rows), answered)
    log.info("local log query site=%s user=%s rows=%d answered=%d/%d %dms", site_id, user.email, len(rows),
             len(answered), len(agents), elapsed_ms)
    if not answered:
        raise HTTPException(504, "; ".join(errors) or "Collector did not answer")
    return {
        "site_id": site_id, "site_name": site_name, "tenant_name": tenant_name,
        "effective_upload_logs": effective, "stored_centrally": False,
        "items": rows, "count": len(rows),
        "total": sum(a.get("total", 0) for a in agent_out if a["status"] == "ok"),
        "total_capped": any(a.get("total_capped") for a in agent_out),
        "truncated": any(a.get("truncated") for a in agent_out) or len(rows) < sum(
            a.get("rows", 0) for a in agent_out if a["status"] == "ok"),
        "agents": agent_out, "errors": errors, "elapsed_ms": elapsed_ms,
    }
