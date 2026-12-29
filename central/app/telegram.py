"""Telegram Bot notifications: the same alert events and the same tenant / site / rule routing as e-mail.

Debounce and cooldown happen in the alert engine before an event exists, so this module sends exactly one
message per chat and alert event. The bot token is part of the request URL: it must never reach a log line,
an exception text, the database (other than encrypted) or an API response.
"""
import asyncio
import html
import logging
import re
from urllib.parse import urlsplit

import httpx
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from . import db as dbmod
from .config import get_settings
from .crypto import decrypt
from .models import AlertEvent, Device, Site, TelegramRecipient, TelegramSettings, Tenant

log = logging.getLogger("netwatch.telegram")
# httpx logs every request URL at INFO (and httpcore more at DEBUG); the URL contains the token
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)

TIMEOUT = httpx.Timeout(15, connect=10)
MAX_ATTEMPTS = 4
BACKOFF = (1, 3, 9)  # seconds before attempts 2, 3, 4
MAX_RETRY_AFTER = 60  # upper bound for Telegram's 429 retry_after
MAX_BODY_CHARS = 1000  # keeps messages short and far below Telegram's 4096 limit

_CHAT_ID = re.compile(r"-?[1-9][0-9]{0,18}|@[A-Za-z][A-Za-z0-9_]{3,31}")
_TOKEN = re.compile(r"[0-9]{6,12}:[A-Za-z0-9_-]{30,64}")
_ICONS = {"critical": "🔴", "warning": "🟠", "info": "🔵"}

_sleep = asyncio.sleep  # test seam
_transport: httpx.AsyncBaseTransport | None = None  # test seam: a mocked Bot API


class TelegramError(Exception):
    """Delivery problem; the text never contains the token."""


def normalize_chat_id(value: str) -> str:
    """User / group / channel ID (groups are negative) or @channelusername (case-insensitive)."""
    v = value.strip()
    if not _CHAT_ID.fullmatch(v):
        raise ValueError("Chat ID must be a number (e.g. 123456789 or -1001234567890) or @channelusername")
    return v.lower()


def valid_token(value: str) -> bool:
    return bool(_TOKEN.fullmatch(value))


async def get_config(db: AsyncSession) -> TelegramSettings:
    s = await db.get(TelegramSettings, 1)
    if s is None:
        s = TelegramSettings(id=1, enabled=False)
        db.add(s)
        await db.flush()
    return s


def reveal_token(cfg: TelegramSettings) -> str:
    if not cfg.bot_token_enc:
        raise TelegramError("The Telegram bot token is not set")
    token = decrypt(cfg.bot_token_enc)
    if not token:
        raise TelegramError("The stored bot token cannot be decrypted (NETWATCH_SECRET changed?); enter it again")
    return token


def _api_base() -> str:
    base = get_settings().telegram_api_base.strip().rstrip("/")
    u = urlsplit(base)
    if u.scheme == "https" and u.hostname:
        return base
    if u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost", "::1"):  # local test server
        return base
    raise TelegramError("NETWATCH_TELEGRAM_API_BASE must be an https:// URL")


async def _send_one(client: httpx.AsyncClient, token: str, chat_id: str, text: str, attempts: int) -> None:
    url = f"{_api_base()}/bot{token}/sendMessage"
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    for attempt in range(attempts):
        delay = BACKOFF[min(attempt, len(BACKOFF) - 1)]
        try:
            r = await client.post(url, json=payload)
        except httpx.TimeoutException:
            error = "Telegram API did not respond in time"
        except httpx.HTTPError as exc:
            error = f"Telegram API request failed: {type(exc).__name__}: {exc}"
        else:
            try:
                data = r.json()
            except ValueError:
                data = {}
            if not isinstance(data, dict):
                data = {}
            if r.status_code == 200 and data.get("ok") is True:
                return
            params = data.get("parameters")
            params = params if isinstance(params, dict) else {}
            error = f"Telegram API returned {r.status_code}: {str(data.get('description') or 'no description')[:300]}"
            if params.get("migrate_to_chat_id"):
                error += f" (new chat ID: {params['migrate_to_chat_id']})"
            if r.status_code == 429:
                after = params.get("retry_after")
                if isinstance(after, int):
                    delay = min(max(after, 1), MAX_RETRY_AFTER)
            elif r.status_code < 500:  # wrong token, unknown chat, bot blocked: retrying cannot help
                raise TelegramError(error.replace(token, "***"))
        if attempt < attempts - 1:
            await _sleep(delay)
    raise TelegramError(error.replace(token, "***"))


async def send(token: str, chat_ids: list[str], text: str, *, attempts: int = MAX_ATTEMPTS) -> dict[str, str | None]:
    """Send to every chat independently. Returns {chat_id: None if delivered, else the error}."""
    async def one(client: httpx.AsyncClient, chat_id: str) -> str | None:
        try:
            await _send_one(client, token, chat_id, text, attempts)
            return None
        except TelegramError as exc:
            return str(exc)
        except Exception as exc:  # noqa: BLE001 - one chat must not affect the others
            return f"{type(exc).__name__}: {exc}".replace(token, "***")

    async with httpx.AsyncClient(timeout=TIMEOUT, transport=_transport) as client:
        results = await asyncio.gather(*(one(client, c) for c in chat_ids))
    return dict(zip(chat_ids, results))


async def resolve_chats(db: AsyncSession, tenant_id: int | None, site_id: int | None,
                        rule_id: int | None) -> list[str]:
    """Union of the tenant's, site's and rule's chats, like notify.resolve_recipients."""
    R = TelegramRecipient
    conds = [(R.scope == scope) & (R.scope_id == sid)
             for scope, sid in (("tenant", tenant_id), ("site", site_id), ("rule", rule_id)) if sid]
    if not conds:
        return []
    return sorted(set((await db.execute(select(R.chat_id).where(or_(*conds)))).scalars()))


def render(event: AlertEvent, tenant: str, site: str | None, device: str | None) -> str:
    recovered = event.severity == "info" and " RECOVERED" in event.title
    icon = "✅" if recovered else _ICONS.get(event.severity, "🔵")
    label = "RECOVERED" if recovered else event.severity.upper()
    body = (event.message or "").strip()
    if len(body) > MAX_BODY_CHARS:
        body = body[:MAX_BODY_CHARS - 1] + "…"
    lines = [f"{icon} <b>[{html.escape(label)}] {html.escape(event.title)}</b>", ""]
    if device:
        lines.append(f"<b>Device:</b> {html.escape(device)}")
    lines += [f"<b>Tenant / Site:</b> {html.escape(tenant)} / {html.escape(site or '-')}",
              f"<b>Severity:</b> {html.escape(event.severity)}",
              f"<b>Time:</b> {event.created_at:%Y-%m-%d %H:%M:%S %Z}".rstrip()]
    if body:
        lines += ["", f"<pre>{html.escape(body)}</pre>"]
    return "\n".join(lines)


async def notify_event(event_id: int) -> None:
    async with dbmod.SessionLocal() as db:
        ev = await db.get(AlertEvent, event_id)
        cfg = await db.get(TelegramSettings, 1)
        if not ev or not cfg or not cfg.enabled:
            return
        chats = await resolve_chats(db, ev.tenant_id, ev.site_id, ev.rule_id)
        if not chats:
            return  # Telegram is optional per tenant / site / rule
        tenant = await db.get(Tenant, ev.tenant_id)
        site = await db.get(Site, ev.site_id) if ev.site_id else None
        dev = await db.get(Device, ev.device_id) if ev.device_id else None
        text = render(ev, tenant.name if tenant else "?", site.name if site else None,
                      f"{dev.name} ({dev.ip})" if dev else None)
        try:
            token, problem = reveal_token(cfg), None
        except TelegramError as exc:
            token, problem = None, str(exc)
    # retries can take minutes: no database connection is held while sending
    results = await send(token, chats, text) if token else {c: problem for c in chats}
    sent = [c for c, err in results.items() if err is None]
    failed = {c: err for c, err in results.items() if err is not None}
    if sent:
        log.info("alert %s sent to Telegram chats %s", event_id, sent)
    for chat, err in failed.items():
        log.warning("alert %s Telegram chat %s failed: %s", event_id, chat, err)
    async with dbmod.SessionLocal() as db:
        ev = await db.get(AlertEvent, event_id)
        if ev:  # may have been deleted meanwhile
            ev.telegram_notified_to = sent
            ev.telegram_error = "; ".join(f"{c}: {e}" for c, e in failed.items())[:1000] or None
            await db.commit()
