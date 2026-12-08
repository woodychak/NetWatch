"""Website / URL monitoring state machine (SPEC §5).

up --(check fails)--> failing --(failing for >= down_threshold)--> down [alert]
failing/down --(check ok)--> up   [recovered notice with downtime, only if a down alert was sent]
Short blips that recover before the threshold never notify.
"""
import logging
from datetime import timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import clickhouse, serialize
from .models import Site, UrlMonitor, utcnow
from .realtime import hub
from .schemas import UrlCheckIn

log = logging.getLogger("netwatch.webmon")


def _aware(dt):
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=timezone.utc)


async def apply_check(db: AsyncSession, site: Site, m: UrlMonitor, c: UrlCheckIn, engine) -> None:
    ts = _aware(c.ts)
    old_status = m.status
    m.last_check = ts
    m.last_status_code = c.status_code
    m.last_response_ms = c.response_ms
    m.last_error = (c.error or "")[:500]

    if c.ssl_expires_at is not None:
        exp = _aware(c.ssl_expires_at)
        if m.ssl_expires_at is None or abs((_aware(m.ssl_expires_at) - exp).total_seconds()) > 1:
            m.ssl_expires_at = exp
            m.ssl_alerted_for = None  # new certificate -> new reminder cycle
        m.ssl_issuer = (c.ssl_issuer or "")[:300]

    if c.ok:
        if m.down_since is not None:
            downtime = ts - _aware(m.down_since)
            if m.down_alerted and engine:
                m.status = "up"
                await engine.on_website_recovered(db, site, m, downtime)
            log.info("monitor %s recovered after %s (alerted=%s)", m.name, downtime, m.down_alerted)
        m.status, m.down_since, m.down_alerted = "up", None, False
    else:
        if m.down_since is None:
            m.down_since = ts
        elapsed = (ts - _aware(m.down_since)).total_seconds()
        if m.down_alerted:
            m.status = "down"
        elif elapsed >= m.down_threshold_seconds:
            m.status, m.down_alerted = "down", True
            if engine:
                await engine.on_website_down(db, site, m)
        else:
            m.status = "failing"

    if m.ssl_expires_at is not None and m.ssl_warn_days > 0 and m.url.lower().startswith("https"):
        days_left = (_aware(m.ssl_expires_at) - utcnow()).total_seconds() / 86400
        if days_left <= m.ssl_warn_days and m.ssl_alerted_for is None:
            m.ssl_alerted_for = m.ssl_expires_at
            if engine:
                await engine.on_ssl_expiry(db, site, m, days_left)

    if old_status != m.status:
        log.info("monitor %s %s -> %s", m.name, old_status, m.status)


async def process_url_checks(db: AsyncSession, site: Site, checks: list[UrlCheckIn]) -> int:
    ids = {c.monitor_id for c in checks}
    monitors = {m.id: m for m in (await db.execute(
        select(UrlMonitor).where(UrlMonitor.id.in_(ids), UrlMonitor.site_id == site.id))).scalars()}
    try:
        from .alerting import engine
    except ImportError:
        engine = None
    rows = []
    for c in sorted(checks, key=lambda x: x.ts):
        m = monitors.get(c.monitor_id)
        if m is None:
            continue  # unknown monitor or belongs to another site
        await apply_check(db, site, m, c, engine)
        rows.append([clickhouse.utc_naive(c.ts), site.tenant_id, site.id, m.id, 1 if c.ok else 0,
                     c.status_code or 0, float(c.response_ms or 0), (c.error or "")[:500]])
    await clickhouse.insert_url_checks(rows)
    for m in monitors.values():
        hub.publish("website", serialize.monitor(m, site.name, site.tenant_id), tenant_id=site.tenant_id)
    return len(rows)


async def mark_stale(db: AsyncSession) -> None:
    """Monitors whose collector stopped reporting become 'unknown' (down_since is kept)."""
    now = utcnow()
    rows = (await db.execute(select(UrlMonitor, Site).join(Site).where(
        UrlMonitor.enabled.is_(True), UrlMonitor.status != "unknown", UrlMonitor.last_check.is_not(None)))).all()
    for m, site in rows:
        if now - _aware(m.last_check) > timedelta(seconds=3 * m.interval_seconds + 60):
            m.status = "unknown"
            hub.publish("website", serialize.monitor(m, site.name, site.tenant_id), tenant_id=site.tenant_id)
