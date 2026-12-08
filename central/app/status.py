"""Device status tracking from collector poll results."""
import logging

from sqlalchemy.ext.asyncio import AsyncSession

from .config import get_settings
from .models import Device, Site, utcnow
from .realtime import hub
from .schemas import MetricIn

log = logging.getLogger("netwatch.status")
_failures: dict[int, int] = {}  # device_id -> consecutive failed polls


def evaluate(m: MetricIn) -> tuple[str, str]:
    """Return (status, reason) for one poll result."""
    if not m.reachable:
        return "down", (m.error or f"{m.source} unreachable")[:300]
    d = m.data or {}
    problems = []
    health = str(d.get("health", "OK"))
    if health.lower() in ("warning", "critical"):
        problems.append(f"health {health}")
    for psu in d.get("psus", []) or []:
        if str(psu.get("health", "OK")).lower() not in ("ok", ""):
            problems.append(f"{psu.get('name', 'PSU')} {psu.get('health')}")
    if d.get("power_state") and str(d["power_state"]).lower() != "on":
        problems.append(f"power {d['power_state']}")
    if (down := d.get("if_down")) and d.get("if_total"):
        if down >= d["if_total"]:
            problems.append("all interfaces down")
    if problems:
        return "degraded", ", ".join(problems)[:300]
    return "up", ""


async def set_status(db: AsyncSession, site: Site, dev: Device, status: str, reason: str) -> None:
    old = dev.status
    dev.status, dev.status_reason = status, reason
    if old == status:
        return
    dev.status_changed_at = utcnow()
    log.info("device %s (%s) %s -> %s %s", dev.name, dev.ip, old, status, reason)
    hub.publish("device_status", {"id": dev.id, "name": dev.name, "site_id": site.id, "old": old,
                                  "status": status, "reason": reason, "at": dev.status_changed_at},
                tenant_id=site.tenant_id)
    try:
        from .alerting import engine
    except ImportError:
        return
    await engine.on_device_status(db, site, dev, old, status)


async def process_metrics(db: AsyncSession, site: Site, metrics: list[MetricIn], by_id: dict) -> int:
    n = 0
    for m in sorted(metrics, key=lambda x: x.ts):
        dev = by_id.get(m.device_id)
        if dev is None:
            continue  # device not in this agent's site: ignore
        status, reason = evaluate(m)
        dev.last_poll = utcnow()
        if status == "down":
            _failures[dev.id] = _failures.get(dev.id, 0) + 1
            needed = get_settings().device_down_after_failures
            if _failures[dev.id] < needed and dev.status != "down":
                dev.status_reason = f"{reason} ({_failures[dev.id]}/{needed} failed polls)"[:300]
                continue
        else:
            _failures.pop(dev.id, None)
        if m.reachable:
            dev.last_seen = dev.last_poll
            dev.metrics = {**(m.data or {}), "source": m.source, "ts": m.ts.isoformat()}
        await set_status(db, site, dev, status, reason)
        hub.publish("device_metrics", {"id": dev.id, "metrics": dev.metrics, "status": dev.status,
                                       "last_poll": dev.last_poll}, tenant_id=site.tenant_id)
        n += 1
    return n
