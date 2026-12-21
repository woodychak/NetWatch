"""Device status tracking from collector poll results.

A device can be polled two ways (SNMP and Redfish). Failures and reachability are tracked per (device, source):
one source failing while the other answers is not an outage (the failing source is shown in status_reason);
the device goes down only when every enabled source has failed ``device_down_after_failures`` times in a row.
"""
import logging
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from . import components
from .config import get_settings
from .models import Device, Site, utcnow
from .realtime import hub
from .schemas import MetricIn

log = logging.getLogger("netwatch.status")
SOURCES = ("snmp", "redfish")
SOURCE_STALE_SECONDS = 600  # a source silent this long (disabled, old collector) no longer counts either way

_failures: dict[tuple[int, str], int] = {}  # (device_id, source) -> consecutive failed polls
_last: dict[tuple[int, str], dict] = {}     # (device_id, source) -> {"ok": bool, "ts": datetime, "error": str}
_base_reason: dict[int, str] = {}           # device_id -> last status reason from a reachable source


def _aware(ts: datetime) -> datetime:
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def _enabled(dev: Device, current: str) -> list[str]:
    on = {"snmp": bool(dev.poll_snmp), "redfish": bool(dev.poll_redfish)}
    return [s for s in SOURCES if on[s] or s == current]


def _known(dev_id: int, source: str, now: datetime) -> dict | None:
    """Last result of one source, unless it is stale."""
    st = _last.get((dev_id, source))
    if st is None or (_aware(now) - _aware(st["ts"])).total_seconds() > SOURCE_STALE_SECONDS:
        return None
    return st


def _failing_notes(dev: Device, current: str, now: datetime) -> list[str]:
    """Enabled sources that are currently failing, e.g. ``redfish unreachable: timeout (1/2)``."""
    needed = get_settings().device_down_after_failures
    notes = []
    for s in _enabled(dev, current):
        st = _known(dev.id, s, now)
        if st and not st["ok"]:
            n = _failures.get((dev.id, s), 0)
            notes.append(f"{s} unreachable: {st['error']}" + (f" ({n}/{needed})" if n < needed else ""))
    return notes


def _join(*parts: str) -> str:
    return "; ".join(p for p in parts if p)[:300]


def reset(dev_id: int | None = None) -> None:
    """Forget failure tracking (all devices, or one)."""
    for d in (_failures, _last):
        for k in [k for k in d if dev_id is None or k[0] == dev_id]:
            del d[k]
    if dev_id is None:
        _base_reason.clear()
    else:
        _base_reason.pop(dev_id, None)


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
        key = (dev.id, m.source)
        prev = _last.get(key)
        if not m.reachable and prev and _aware(m.ts) <= _aware(prev["ts"]):
            continue  # same (or older) failed poll of this source delivered again: count it once
        dev.last_poll = utcnow()
        _last[key] = {"ok": m.reachable, "ts": m.ts, "error": reason if not m.reachable else ""}
        if status == "down":
            fails = _failures[key] = _failures.get(key, 0) + 1
            needed = get_settings().device_down_after_failures
            others = [s for s in _enabled(dev, m.source) if s != m.source]
            peers = {s: _known(dev.id, s, m.ts) for s in others}
            if any(st and st["ok"] for st in peers.values()):
                # another source still answers: the device is reachable, only this source is failing
                if dev.status != "down":
                    dev.status_reason = _join(_base_reason.get(dev.id, ""), *_failing_notes(dev, m.source, m.ts))
                continue
            failing = {s: st for s, st in peers.items() if st}  # known, failing peers
            all_failed = fails >= needed and all(_failures.get((dev.id, s), 0) >= needed for s in failing)
            if failing:
                reason = _join(f"{m.source}: {reason}", *(f"{s}: {st['error']}" for s, st in failing.items()))
            if not all_failed and dev.status != "down":
                progress = ", ".join(f"{s} {_failures.get((dev.id, s), 0)}/{needed}" for s in [m.source, *failing])
                dev.status_reason = f"{reason} ({progress} failed polls)"[:300] if failing else \
                    f"{reason} ({fails}/{needed} failed polls)"[:300]
                continue
        else:
            _failures.pop(key, None)
            _base_reason[dev.id] = reason
            reason = _join(reason, *_failing_notes(dev, m.source, m.ts))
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
