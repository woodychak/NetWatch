"""Device status tracking from collector poll results."""
import logging

from sqlalchemy.ext.asyncio import AsyncSession

from . import components
from .config import get_settings
from .models import Device, Site, utcnow
from .realtime import hub
from .schemas import MetricIn

log = logging.getLogger("netwatch.status")
_failures: dict[int, int] = {}  # device_id -> consecutive failed polls


def evaluate(m: MetricIn, data: dict | None = None, faults: list[dict] | None = None) -> tuple[str, str]:
    """Return (status, reason) for one poll result. ``data`` = the device's merged metrics (SNMP + Redfish)
    so a device polled both ways does not flap between the two sources' views."""
    if not m.reachable:
        return "down", (m.error or f"{m.source} unreachable")[:300]
    d = data if data is not None else (m.data or {})
    problems = []
    health = str(d.get("health", "OK"))
    if health.lower() in ("warning", "critical"):
        problems.append(f"health {health}")
    if faults is None:  # open faults of all sources (SNMP + Redfish); default: this data only
        faults = list(components.faults(d)[1].values())
    worst_first = sorted(faults, key=lambda f: -components.RANK.get(f["health"], 0))
    problems += [components.describe(f) for f in worst_first[:8]]
    if len(worst_first) > 8:
        problems.append(f"+{len(worst_first) - 8} more")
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


async def _component_alerts(db: AsyncSession, site: Site, dev: Device, m: MetricIn,
                            state: dict, newly: dict, recovered: dict) -> None:
    try:
        from .alerting import engine
    except ImportError:
        engine = None
    if engine is not None and (newly or recovered):
        alerted = await engine.on_components(db, site, dev, newly, recovered)
        for k in alerted:
            state[m.source]["faults"][k]["alerted"] = True
    dev.component_state = state  # new object: JSON change detected


async def process_metrics(db: AsyncSession, site: Site, metrics: list[MetricIn], by_id: dict) -> int:
    n = 0
    for m in sorted(metrics, key=lambda x: x.ts):
        dev = by_id.get(m.device_id)
        if dev is None:
            continue  # device not in this agent's site: ignore
        merged = state = newly = recovered = None
        if m.reachable:
            merged = components.merge_metrics(dev.metrics, m.source, m.data or {}, m.ts)
            state, newly, recovered, _ = components.diff(dev.component_state, m.source, m.data or {}, utcnow())
        status, reason = evaluate(m, merged, components.open_faults(state) if m.reachable else None)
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
            dev.metrics = merged
        await set_status(db, site, dev, status, reason)
        if m.reachable:
            await _component_alerts(db, site, dev, m, state, newly, recovered)
        hub.publish("device_metrics", {"id": dev.id, "metrics": {k: v for k, v in (dev.metrics or {}).items() if k != "_owners"}, "status": dev.status,
                                       "last_poll": dev.last_poll}, tenant_id=site.tenant_id)
        n += 1
    return n
