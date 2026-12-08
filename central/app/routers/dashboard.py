from datetime import timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import clickhouse
from ..db import get_db
from ..models import Agent, AlertEvent, Device, Site, UrlMonitor, User, utcnow
from ..security import current_user, tenant_scope

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


@router.get("/summary")
async def summary(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    scope = tenant_scope(user)

    def scoped(q, site_col):
        return q.join(Site, site_col == Site.id).where(Site.tenant_id == scope) if scope is not None else q

    dev = dict((await db.execute(scoped(select(Device.status, func.count()).group_by(Device.status),
                                        Device.site_id))).all())
    ag = dict((await db.execute(scoped(select(Agent.status, func.count()).group_by(Agent.status),
                                       Agent.site_id))).all())
    mon = dict((await db.execute(scoped(select(UrlMonitor.status, func.count()).where(UrlMonitor.enabled.is_(True))
                                        .group_by(UrlMonitor.status), UrlMonitor.site_id))).all())
    aq = select(func.count()).select_from(AlertEvent).where(AlertEvent.acknowledged.is_(False),
                                                            AlertEvent.created_at > utcnow() - timedelta(days=7))
    if scope is not None:
        aq = aq.where(AlertEvent.tenant_id == scope)
    open_alerts = (await db.execute(aq)).scalar_one()
    where = "ts > now() - INTERVAL 1 HOUR" + (f" AND tenant_id = {int(scope)}" if scope is not None else "")
    try:
        logs_1h, errors_1h = (await clickhouse.query(
            f"SELECT count(), countIf(severity <= 3) FROM logs WHERE {where}")).result_rows[0]
    except Exception:  # noqa: BLE001
        logs_1h = errors_1h = None
    return {"devices": dev, "agents": ag, "websites": mon, "open_alerts": open_alerts,
            "logs_last_hour": logs_1h, "errors_last_hour": errors_1h}
