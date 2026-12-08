"""Website / URL monitors (SPEC §5)."""
from datetime import timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit, clickhouse, serialize
from ..db import get_db
from ..models import Site, Tenant, UrlMonitor, User
from ..schemas import UrlMonitorIn
from ..security import current_user, ensure_tenant, require_admin, tenant_scope
from .devices import bump_site_config

router = APIRouter(prefix="/api/monitors", tags=["websites"])


def _q():
    return (select(UrlMonitor, Site.name, Site.tenant_id, Tenant.name).join(Site, UrlMonitor.site_id == Site.id)
            .join(Tenant, Site.tenant_id == Tenant.id))


async def _uptime(ids: list[int]) -> dict[int, dict]:
    if not ids:
        return {}
    try:
        res = await clickhouse.query(
            "SELECT monitor_id, "
            "avgIf(ok, ts > now() - INTERVAL 1 DAY), countIf(ts > now() - INTERVAL 1 DAY), "
            "avg(ok), count(), avgIf(response_ms, ok = 1 AND ts > now() - INTERVAL 1 DAY) "
            "FROM url_checks WHERE ts > now() - INTERVAL 7 DAY AND monitor_id IN {ids:Array(UInt32)} "
            "GROUP BY monitor_id", {"ids": ids})
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    for mid, up24, n24, up7, n7, avg_ms in res.result_rows:
        out[mid] = {"uptime_24h": round(up24 * 100, 3) if n24 else None,
                    "uptime_7d": round(up7 * 100, 3) if n7 else None,
                    "checks_24h": n24,
                    "avg_response_ms_24h": round(avg_ms, 1) if avg_ms == avg_ms and avg_ms else None}
    return out


@router.get("")
async def list_monitors(site_id: int | None = None, user: User = Depends(current_user),
                        db: AsyncSession = Depends(get_db)):
    q = _q().order_by(Tenant.name, Site.name, UrlMonitor.name)
    if (scope := tenant_scope(user)) is not None:
        q = q.where(Site.tenant_id == scope)
    if site_id:
        q = q.where(UrlMonitor.site_id == site_id)
    rows = (await db.execute(q)).all()
    stats = await _uptime([m.id for m, *_ in rows])
    return [serialize.monitor(m, sn, tid, tn) | stats.get(m.id, {}) for m, sn, tid, tn in rows]


async def _get(db: AsyncSession, user: User, monitor_id: int):
    row = (await db.execute(_q().where(UrlMonitor.id == monitor_id))).first()
    if not row:
        raise HTTPException(404, "Not found")
    ensure_tenant(user, row[2])
    return row


@router.get("/{monitor_id}")
async def get_monitor(monitor_id: int, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    m, sn, tid, tn = await _get(db, user, monitor_id)
    return serialize.monitor(m, sn, tid, tn) | (await _uptime([m.id])).get(m.id, {})


@router.get("/{monitor_id}/history")
async def history(monitor_id: int, hours: int = Query(24, ge=1, le=24 * 7), user: User = Depends(current_user),
                  db: AsyncSession = Depends(get_db)):
    """Response-time series + per-bucket availability for charts."""
    m, *_ = await _get(db, user, monitor_id)
    first = (await clickhouse.query(
        f"SELECT dateDiff('second', min(ts), now()), count() FROM url_checks WHERE monitor_id = {{mid:UInt32}} "
        f"AND ts > now() - INTERVAL {hours} HOUR", {"mid": m.id})).result_rows[0]
    span = min(hours * 3600, first[0]) if first[1] else hours * 3600
    # never finer than the check interval, at most ~120 points
    bucket = max(m.interval_seconds, int(span // 120), 30)
    res = await clickhouse.query(
        f"SELECT toStartOfInterval(ts, INTERVAL {bucket} SECOND) AS b, avgIf(response_ms, ok = 1), "
        f"maxIf(response_ms, ok = 1), sum(ok), count() FROM url_checks "
        f"WHERE monitor_id = {{mid:UInt32}} AND ts > now() - INTERVAL {hours} HOUR GROUP BY b ORDER BY b",
        {"mid": m.id})
    recent = await clickhouse.query(
        "SELECT ts, ok, status_code, response_ms, error FROM url_checks WHERE monitor_id = {mid:UInt32} "
        "ORDER BY ts DESC LIMIT 50", {"mid": m.id})

    def iso(t):
        return t.replace(tzinfo=timezone.utc).isoformat() if t.tzinfo is None else t.isoformat()

    return {
        "bucket_seconds": bucket,
        "points": [{"t": iso(b), "avg_ms": round(a, 1) if a == a else None, "max_ms": round(mx, 1) if mx == mx else None,
                    "ok": int(ok), "total": n} for b, a, mx, ok, n in res.result_rows],
        "recent": [{"ts": iso(t), "ok": bool(ok), "status_code": sc or None, "response_ms": round(ms, 1),
                    "error": err} for t, ok, sc, ms, err in recent.result_rows],
    }


@router.post("", status_code=201)
async def create_monitor(body: UrlMonitorIn, request: Request, user: User = Depends(require_admin),
                         db: AsyncSession = Depends(get_db)):
    if not await db.get(Site, body.site_id):
        raise HTTPException(400, "Unknown site")
    m = UrlMonitor(**body.model_dump())
    db.add(m)
    await db.flush()
    await bump_site_config(db, m.site_id)
    await audit.record(db, "monitor.create", user=user, target_type="monitor", target_id=m.id,
                       detail=body.model_dump(), request=request)
    return serialize.monitor(m)


@router.put("/{monitor_id}")
async def update_monitor(monitor_id: int, body: UrlMonitorIn, request: Request, user: User = Depends(require_admin),
                         db: AsyncSession = Depends(get_db)):
    m = await db.get(UrlMonitor, monitor_id)
    if not m:
        raise HTTPException(404, "Not found")
    old_site = m.site_id
    if body.url != m.url:  # new target: reset state
        m.status, m.down_since, m.down_alerted, m.ssl_expires_at, m.ssl_alerted_for = "unknown", None, False, None, None
    for k, v in body.model_dump().items():
        setattr(m, k, v)
    await bump_site_config(db, old_site, m.site_id)
    await audit.record(db, "monitor.update", user=user, target_type="monitor", target_id=m.id,
                       detail=body.model_dump(), request=request)
    return serialize.monitor(m)


@router.delete("/{monitor_id}", status_code=204)
async def delete_monitor(monitor_id: int, request: Request, user: User = Depends(require_admin),
                         db: AsyncSession = Depends(get_db)):
    m = await db.get(UrlMonitor, monitor_id)
    if not m:
        raise HTTPException(404, "Not found")
    await db.delete(m)
    await bump_site_config(db, m.site_id)
    await audit.record(db, "monitor.delete", user=user, target_type="monitor", target_id=monitor_id,
                       detail={"name": m.name, "url": m.url}, request=request)
