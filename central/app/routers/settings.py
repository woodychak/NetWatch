import html

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit, notify, telegram
from ..config import get_settings
from ..crypto import encrypt
from ..db import get_db
from ..models import User, utcnow
from ..schemas import SmtpIn, TelegramIn, TestEmailIn, TestTelegramIn
from ..security import require_admin

router = APIRouter(prefix="/api/settings", tags=["settings"])


def _out(s) -> dict:
    return {"host": s.host, "port": s.port, "security": s.security, "username": s.username,
            "password_set": bool(s.password_enc), "from_addr": s.from_addr, "enabled": s.enabled,
            "updated_at": s.updated_at, "allowed_hosts": get_settings().smtp_allowlist}


@router.get("/smtp")
async def get_smtp(_: User = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    s = await notify.get_smtp(db)
    await db.commit()
    return _out(s)


@router.put("/smtp")
async def put_smtp(body: SmtpIn, request: Request, user: User = Depends(require_admin),
                   db: AsyncSession = Depends(get_db)):
    try:
        notify.check_host_allowed(body.host)
    except notify.SmtpNotAllowed as exc:
        raise HTTPException(400, str(exc))
    s = await notify.get_smtp(db)
    s.host, s.port, s.security, s.username = body.host.strip(), body.port, body.security, body.username
    s.from_addr, s.enabled, s.updated_at = body.from_addr, body.enabled, utcnow()
    if body.password is not None:
        s.password_enc = encrypt(body.password) if body.password else None
    await audit.record(db, "settings.smtp_update", user=user, target_type="smtp",
                       detail=body.model_dump(exclude={"password"}) | {"password_changed": body.password is not None},
                       request=request)
    return _out(s)


@router.post("/smtp/test")
async def test_smtp(body: TestEmailIn, request: Request, user: User = Depends(require_admin),
                    db: AsyncSession = Depends(get_db)):
    s = await notify.get_smtp(db)
    ok, error = True, None
    try:
        await notify.send_email(
            db, [body.to], "[NetWatch] Test email",
            f"This is a test email from NetWatch.\n\nSMTP: {s.host}:{s.port} ({s.security})\n"
            f"Requested by: {user.email}\nTime: {utcnow():%Y-%m-%d %H:%M:%S %Z}\n",
            f"<p>This is a <b>test email</b> from NetWatch.</p><p>SMTP: {s.host}:{s.port} ({s.security})<br>"
            f"Requested by: {user.email}</p>")
    except Exception as exc:  # noqa: BLE001
        ok, error = False, str(exc)
    await audit.record(db, "settings.smtp_test", user=user, target_type="smtp",
                       detail={"to": body.to, "ok": ok, "error": error}, request=request)
    if not ok:
        raise HTTPException(502, f"Test email failed: {error}")
    return {"ok": True, "message": f"Test email sent to {body.to} via {s.host}:{s.port}"}


def _telegram_out(s) -> dict:
    return {"enabled": s.enabled, "token_set": bool(s.bot_token_enc), "updated_at": s.updated_at}


@router.get("/telegram")
async def get_telegram(_: User = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    s = await telegram.get_config(db)
    await db.commit()
    return _telegram_out(s)


@router.put("/telegram")
async def put_telegram(body: TelegramIn, request: Request, user: User = Depends(require_admin),
                       db: AsyncSession = Depends(get_db)):
    token = (body.bot_token or "").strip()
    if token and not telegram.valid_token(token):  # never echo the value, not even an invalid one
        raise HTTPException(400, "The bot token format is not valid (expected 123456789:ABC… from @BotFather)")
    s = await telegram.get_config(db)
    cleared = body.clear_token and not token and bool(s.bot_token_enc)
    if token:
        s.bot_token_enc = encrypt(token)
    elif body.clear_token:
        s.bot_token_enc = None
    if body.enabled and not s.bot_token_enc:
        raise HTTPException(400, "Set a bot token to enable Telegram notifications")
    s.enabled, s.updated_at = body.enabled, utcnow()
    await audit.record(db, "settings.telegram_update", user=user, target_type="telegram",
                       detail={"enabled": s.enabled, "token_changed": bool(token), "token_cleared": cleared},
                       request=request)
    return _telegram_out(s)


@router.post("/telegram/test")
async def test_telegram(body: TestTelegramIn, request: Request, user: User = Depends(require_admin),
                        db: AsyncSession = Depends(get_db)):
    """Uses the saved token; works while notifications are still disabled so the bot can be checked first."""
    s = await telegram.get_config(db)
    try:
        token = telegram.reveal_token(s)
    except telegram.TelegramError as exc:
        raise HTTPException(400, str(exc))
    text = (f"🧪 <b>[NetWatch] Test message</b>\n\nTelegram notifications work.\n"
            f"<b>Requested by:</b> {html.escape(user.email)}\n<b>Time:</b> {utcnow():%Y-%m-%d %H:%M:%S %Z}")
    # one attempt: the admin is waiting for the answer and can simply press the button again
    error = (await telegram.send(token, [body.chat_id], text, attempts=1))[body.chat_id]
    await audit.record(db, "settings.telegram_test", user=user, target_type="telegram",
                       detail={"chat_id": body.chat_id, "ok": error is None, "error": error}, request=request)
    if error:
        raise HTTPException(502, f"Test message failed: {error}")
    return {"ok": True, "message": f"Test Telegram message sent to {body.chat_id}"}
