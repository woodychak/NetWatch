"""Alert engine: keyword, device offline/recovered, agent offline, website down/recovered, SSL expiry."""
import asyncio
import logging
import time
from collections import OrderedDict
from datetime import timedelta

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from . import notify, serialize
from .models import Agent, AlertEvent, AlertRule, Device, Site, UrlMonitor
from .schemas import CollectorAlertIn

SEVERITY_NAMES = ["emerg", "alert", "crit", "err", "warning", "notice", "info", "debug"]
from .realtime import hub

log = logging.getLogger("netwatch.alerting")


def fmt_duration(td: timedelta) -> str:
    secs = int(td.total_seconds())
    d, rem = divmod(secs, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    parts = [f"{d}d"] if d else []
    if h or d:
        parts.append(f"{h}h")
    if m or h or d:
        parts.append(f"{m}m")
    parts.append(f"{s}s")
    return " ".join(parts)


class Engine:
    def __init__(self) -> None:
        self._last_fired: dict[tuple, float] = {}
        self._cache: dict[tuple, tuple[float, list[AlertRule]]] = {}
        self._down_alerted: set[tuple] = set()  # (rule_id, device_id) with an open "down" alert
        self._seen_events: OrderedDict[str, None] = OrderedDict()  # collector event ids (at-least-once dedup)
        self.tasks: set[asyncio.Task] = set()

    def invalidate(self) -> None:
        self._cache.clear()

    async def rules(self, db: AsyncSession, rule_type: str, tenant_id: int, cached: bool = True) -> list[AlertRule]:
        key = (rule_type, tenant_id)
        hit = self._cache.get(key)
        if cached and hit and time.monotonic() - hit[0] < 10:
            return hit[1]
        rows = (await db.execute(select(AlertRule).where(
            AlertRule.rule_type == rule_type, AlertRule.enabled.is_(True),
            or_(AlertRule.tenant_id.is_(None), AlertRule.tenant_id == tenant_id)))).scalars().all()
        self._cache[key] = (time.monotonic(), list(rows))
        return list(rows)

    def _cooldown_ok(self, rule: AlertRule, subject: object) -> bool:
        key = (rule.id, subject)
        now = time.monotonic()
        last = self._last_fired.get(key)
        if last is not None and now - last < rule.cooldown_seconds:
            return False
        self._last_fired[key] = now
        return True

    async def fire(self, db: AsyncSession, rule: AlertRule | None, site: Site, title: str, message: str, *,
                   severity: str | None = None, device_id: int | None = None,
                   agent_id: int | None = None, origin: str = "central") -> AlertEvent:
        ev = AlertEvent(rule_id=rule.id if rule else None, tenant_id=site.tenant_id, site_id=site.id,
                        device_id=device_id, agent_id=agent_id, title=title[:300], message=message,
                        severity=severity or (rule.severity if rule else "warning"), origin=origin)
        db.add(ev)
        await db.commit()  # the notifier uses its own session
        log.info("ALERT %s: %s", ev.id, title)
        hub.publish("alert", serialize.alert_event(ev), tenant_id=site.tenant_id)
        t = asyncio.create_task(notify.notify_event(ev.id))
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        return ev

    # ---- log keyword rules ----
    async def on_logs(self, db: AsyncSession, site: Site, events: list[dict]) -> None:
        rules = await self.rules(db, "keyword", site.tenant_id)
        if not rules:
            return
        for rule in rules:
            if not rule.keyword:
                continue
            kw = rule.keyword.lower()
            for e in events:
                if kw not in e["message"].lower():
                    continue
                if rule.max_severity is not None and e["severity"] > rule.max_severity:
                    continue
                if not self._cooldown_ok(rule, e["device_id"] or e["source_ip"]):
                    continue
                who = f"{e['device_name']} ({e['source_ip']})" if e["device_name"] else e["source_ip"]
                await self.fire(db, rule, site, f"{rule.name} on {who}",
                                f"Matched keyword \"{rule.keyword}\"\n\n{e['ts']}  {e['hostname']} "
                                f"{e['app_name']} [{e['severity_name']}]\n{e['message']}",
                                device_id=e["device_id"])

    # ---- keyword matches evaluated on the collector (local-only log mode) ----
    def _first_seen(self, event_id: str) -> bool:
        if event_id in self._seen_events:
            return False
        self._seen_events[event_id] = None
        while len(self._seen_events) > 20000:
            self._seen_events.popitem(last=False)
        return True

    async def on_collector_alerts(self, db: AsyncSession, site: Site, agent: Agent,
                                  alerts: list[CollectorAlertIn]) -> dict:
        """Turn collector-side keyword matches into alert events + e-mail. The collector applies the rule
        cooldown itself; here we only check the rule is valid for this site and drop retransmissions."""
        result = {"accepted": 0, "duplicate": 0, "ignored": 0}
        if not alerts:
            return result
        rules = {r.id: r for r in await self.rules(db, "keyword", site.tenant_id)}
        devices = {d.ip: d for d in (await db.execute(select(Device).where(Device.site_id == site.id))).scalars()}
        for a in alerts:
            rule = rules.get(a.rule_id)
            if rule is None or not rule.keyword:  # disabled/deleted/other tenant's rule
                result["ignored"] += 1
                continue
            if not self._first_seen(f"{agent.id}:{a.event_id}"):
                result["duplicate"] += 1
                continue
            dev = devices.get(a.source_ip)
            who = f"{dev.name} ({a.source_ip})" if dev else a.source_ip
            more = f" ({a.match_count} matches)" if a.match_count > 1 else ""
            await self.fire(
                db, rule, site, f"{rule.name} on {who}{more}",
                f"Matched keyword \"{rule.keyword}\" on collector {agent.name} ({site.name}).\n\n"
                f"{a.ts.isoformat()}  {a.hostname} {a.app_name} [{SEVERITY_NAMES[a.severity]}]\n"
                f"Matches in this event: {a.match_count}\n\n"
                f"{site.name} keeps logs local-only (upload_logs = false): the log line itself stays on the "
                f"site collector and is not stored by NetWatch central.\n"
                f"View it on the collector: python -m collector.locallogs search \"{rule.keyword}\"",
                device_id=dev.id if dev else None, agent_id=agent.id, origin="collector")
            result["accepted"] += 1
        return result

    # ---- device status ----
    async def on_device_status(self, db: AsyncSession, site: Site, dev: Device, old: str, new: str) -> None:
        for rule in await self.rules(db, "device_offline", site.tenant_id):
            key = (rule.id, dev.id)
            if new == "down" and old != "down":
                if self._cooldown_ok(rule, dev.id):
                    self._down_alerted.add(key)
                    await self.fire(db, rule, site, f"Device DOWN: {dev.name} ({dev.ip})",
                                    f"{dev.name} ({dev.vendor} {dev.model}) is not responding.\n"
                                    f"Reason: {dev.status_reason}", device_id=dev.id)
            elif old == "down" and new in ("up", "degraded") and key in self._down_alerted:
                self._down_alerted.discard(key)
                await self.fire(db, rule, site, f"Device RECOVERED: {dev.name} ({dev.ip})",
                                f"{dev.name} is responding again (status: {new}).", severity="info",
                                device_id=dev.id)

    # ---- hardware components (vendor profiles / Redfish) ----
    async def on_components(self, db: AsyncSession, site: Site, dev: Device, newly: dict, recovered: dict) -> set:
        """One alert per device and poll for newly failed/degraded components (rule cooldown per component),
        one info alert for components that recovered after an alert. Returns the alerted fault keys."""
        from .components import CRIT, describe

        alerted: set = set()
        for rule in await self.rules(db, "component_health", site.tenant_id):
            fresh = {k: f for k, f in newly.items() if self._cooldown_ok(rule, (dev.id, k))}
            if fresh:
                items = sorted(fresh.values(), key=lambda f: f["health"] != CRIT)
                lines = "\n".join(f"- {describe(f)}" for f in items)
                first = describe(items[0]) + (f" (+{len(items) - 1} more)" if len(items) > 1 else "")
                crit = any(f["health"] == CRIT for f in items)
                await self.fire(db, rule, site, f"Hardware FAULT: {dev.name} - {first}",
                                f"{dev.name} ({dev.ip}, {dev.vendor} {dev.model}) reports:\n{lines}\n\n"
                                f"Device status: {dev.status_reason or dev.status}",
                                severity=rule.severity if crit else "warning", device_id=dev.id)
                alerted |= set(fresh)
            back = [f for f in recovered.values() if f.get("alerted")]
            if back:
                names = ", ".join(f["label"] for f in back[:5]) + (f" (+{len(back) - 5} more)" if len(back) > 5 else "")
                await self.fire(db, rule, site, f"Hardware RECOVERED: {dev.name} - {names}",
                                f"{dev.name} ({dev.ip}): {names} back to OK.", severity="info", device_id=dev.id)
        return alerted

    async def on_agent_offline(self, db: AsyncSession, site: Site, agent: Agent) -> None:
        for rule in await self.rules(db, "agent_offline", site.tenant_id):
            if self._cooldown_ok(rule, agent.id):
                await self.fire(db, rule, site, f"Collector OFFLINE: {agent.name} ({site.name})",
                                f"No heartbeat from collector {agent.name} since {agent.last_heartbeat}. "
                                "Logs are buffered on the collector and will be forwarded on reconnect.",
                                agent_id=agent.id)

    # ---- websites (SPEC §5) ----
    async def on_website_down(self, db: AsyncSession, site: Site, m: UrlMonitor) -> None:
        for rule in await self.rules(db, "website_down", site.tenant_id):
            await self.fire(db, rule, site, f"Website DOWN: {m.name}",
                            f"{m.url} has been failing since {m.down_since:%Y-%m-%d %H:%M:%S %Z} "
                            f"(threshold {m.down_threshold_seconds}s).\nLast error: {m.last_error}")

    async def on_website_recovered(self, db: AsyncSession, site: Site, m: UrlMonitor, downtime: timedelta) -> None:
        for rule in await self.rules(db, "website_down", site.tenant_id):
            await self.fire(db, rule, site, f"Website RECOVERED: {m.name} (down {fmt_duration(downtime)})",
                            f"{m.url} is back up.\nDowntime: {fmt_duration(downtime)} "
                            f"(since {m.down_since:%Y-%m-%d %H:%M:%S %Z}).\n"
                            f"Response: HTTP {m.last_status_code} in {m.last_response_ms or 0:.0f} ms",
                            severity="info")

    async def on_ssl_expiry(self, db: AsyncSession, site: Site, m: UrlMonitor, days_left: float) -> None:
        for rule in await self.rules(db, "ssl_expiry", site.tenant_id):
            expired = days_left < 0
            await self.fire(db, rule, site,
                            f"SSL certificate {'EXPIRED' if expired else 'expiring'}: {m.name} "
                            f"({'expired' if expired else f'{days_left:.0f} days left'})",
                            f"The TLS certificate for {m.url} expires on {m.ssl_expires_at:%Y-%m-%d %H:%M %Z}.\n"
                            f"Issuer: {m.ssl_issuer or '-'}\nReminder threshold: {m.ssl_warn_days} days.",
                            severity="critical" if days_left <= 3 else None)


engine = Engine()
