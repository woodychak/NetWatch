"""Alert notifications: e-mail (here) and Telegram (telegram.py). In development the SMTP host is locked to the
local Mailpit container."""
import asyncio
import html
import logging
from email.message import EmailMessage

import aiosmtplib
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from . import db as dbmod
from . import telegram
from .config import get_settings
from .crypto import decrypt
from .models import AlertEvent, AlertRecipient, Site, SmtpSettings, Tenant

log = logging.getLogger("netwatch.notify")


class SmtpNotAllowed(Exception):
    pass


def check_host_allowed(host: str) -> None:
    allow = get_settings().smtp_allowlist
    if allow and host.strip().lower() not in allow:
        raise SmtpNotAllowed(
            f"SMTP host '{host}' is not permitted. Allowed hosts: {', '.join(allow)} "
            "(NETWATCH_SMTP_ALLOWED_HOSTS; development is locked to the local Mailpit).")


async def get_smtp(db: AsyncSession) -> SmtpSettings:
    s = await db.get(SmtpSettings, 1)
    if s is None:
        s = SmtpSettings(id=1)
        db.add(s)
        await db.flush()
    return s


async def send_email(db: AsyncSession, to: list[str], subject: str, text: str, html_body: str | None = None) -> None:
    cfg = await get_smtp(db)
    if not cfg.enabled:
        raise RuntimeError("E-mail notifications are disabled in SMTP settings")
    check_host_allowed(cfg.host)
    msg = EmailMessage()
    msg["From"] = cfg.from_addr
    msg["To"] = ", ".join(to)
    msg["Subject"] = subject
    msg["X-NetWatch"] = "alert"
    msg.set_content(text)
    if html_body:
        msg.add_alternative(html_body, subtype="html")
    await aiosmtplib.send(
        msg,
        hostname=cfg.host,
        port=cfg.port,
        username=cfg.username or None,
        password=decrypt(cfg.password_enc) if cfg.username else None,
        use_tls=cfg.security == "ssl",
        start_tls=True if cfg.security == "starttls" else False,
        timeout=15,
        validate_certs=False if cfg.host in get_settings().smtp_allowlist else True,
    )


async def resolve_recipients(db: AsyncSession, tenant_id: int | None, site_id: int | None,
                             rule_id: int | None) -> list[str]:
    conds = []
    if tenant_id:
        conds.append((AlertRecipient.scope == "tenant") & (AlertRecipient.scope_id == tenant_id))
    if site_id:
        conds.append((AlertRecipient.scope == "site") & (AlertRecipient.scope_id == site_id))
    if rule_id:
        conds.append((AlertRecipient.scope == "rule") & (AlertRecipient.scope_id == rule_id))
    if not conds:
        return []
    rows = (await db.execute(select(AlertRecipient.email).where(or_(*conds)))).scalars().all()
    return sorted({r.lower() for r in rows})


def render(event: AlertEvent, tenant: str, site: str | None) -> tuple[str, str, str]:
    subject = f"[NetWatch][{event.severity.upper()}] {event.title}"
    lines = [
        event.title, "",
        f"Tenant:   {tenant}",
        f"Site:     {site or '-'}",
        f"Severity: {event.severity}",
        f"Time:     {event.created_at:%Y-%m-%d %H:%M:%S %Z}",
        "", event.message or "", "",
        "-- NetWatch (Zen IT) automated alert",
    ]
    colour = {"critical": "#c62828", "warning": "#ef6c00", "info": "#2e7d32"}.get(event.severity, "#455a64")
    h = (f"<div style='font-family:Arial,sans-serif'><h2 style='color:{colour};margin:0 0 8px'>"
         f"{html.escape(event.title)}</h2><table style='border-collapse:collapse'>"
         f"<tr><td><b>Tenant</b></td><td>{html.escape(tenant)}</td></tr>"
         f"<tr><td><b>Site</b></td><td>{html.escape(site or '-')}</td></tr>"
         f"<tr><td><b>Severity</b></td><td>{html.escape(event.severity)}</td></tr>"
         f"<tr><td><b>Time</b></td><td>{event.created_at:%Y-%m-%d %H:%M:%S %Z}</td></tr></table>"
         f"<pre style='background:#f5f5f5;padding:8px'>{html.escape(event.message or '')}</pre>"
         f"<p style='color:#888'>NetWatch (Zen IT) automated alert</p></div>")
    return subject, "\n".join(lines), h


async def notify_event(event_id: int) -> None:
    """Deliver one alert event on every channel. The channels are independent: a slow or failing one neither
    delays nor breaks the other."""
    channels = {"e-mail": _email_event, "Telegram": telegram.notify_event}
    results = await asyncio.gather(*(send(event_id) for send in channels.values()), return_exceptions=True)
    for name, res in zip(channels, results):
        if isinstance(res, Exception):
            # type only: an unexpected exception text is not guaranteed to be free of secrets
            log.error("alert %s %s notification crashed: %s", event_id, name, type(res).__name__)


async def _email_event(event_id: int) -> None:
    async with dbmod.SessionLocal() as db:
        ev = await db.get(AlertEvent, event_id)
        if not ev:
            return
        to = await resolve_recipients(db, ev.tenant_id, ev.site_id, ev.rule_id)
        if not to:
            ev.notify_error = "no recipients configured"
            await db.commit()
            return
        tenant = await db.get(Tenant, ev.tenant_id)
        site = await db.get(Site, ev.site_id) if ev.site_id else None
        subject, text, h = render(ev, tenant.name if tenant else "?", site.name if site else None)
        try:
            await send_email(db, to, subject, text, h)
            ev.notified_to = to
            ev.notify_error = None
            log.info("alert %s mailed to %s", ev.id, to)
        except Exception as exc:  # noqa: BLE001
            ev.notify_error = str(exc)[:500]
            log.warning("alert %s e-mail failed: %s", ev.id, exc)
        await db.commit()
