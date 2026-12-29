"""Telegram Bot notifications: write-only encrypted token, chat ID validation, routing, formatting / escaping,
retries, cooldown, isolation from e-mail, RBAC. The Bot API is a mocked transport; nothing leaves the process."""
import asyncio
import json
import logging
from datetime import datetime, timezone

import httpx
import pytest
from sqlalchemy import inspect, select, text

from app import db as dbmod, notify, telegram
from app.alerting import engine as alert_engine
from app.config import get_settings
from app.migrate import migrate
from app.models import (AlertEvent, AlertRecipient, AlertRule, AuditLog, Device, Site, TelegramRecipient,
                        TelegramSettings)

from .test_assets import as_admin, as_user, make_env

REAL_NOTIFY = notify.notify_event  # Env stubs it
TOKEN = "123456789:" + "FAKEtoken_" * 3 + "-test"
OTHER = "987654321:" + "OTHERfake_" * 3 + "-test"


class BotApi:
    """Mocked Bot API: answers from a per-chat queue, then 200."""

    def __init__(self, monkeypatch):
        self.calls: list[tuple[str, dict]] = []
        self.answers: dict[str, list] = {}
        self.sleeps: list[float] = []

        def handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content)
            self.calls.append((str(req.url), body))
            queue = self.answers.get(body["chat_id"])
            ans = queue.pop(0) if queue else (200, {"ok": True, "result": {}})
            if isinstance(ans, Exception):
                raise ans
            return httpx.Response(ans[0], json=ans[1])

        async def no_sleep(s):
            self.sleeps.append(s)

        monkeypatch.setattr(telegram, "_transport", httpx.MockTransport(handler))
        monkeypatch.setattr(telegram, "_sleep", no_sleep)

    @property
    def chats(self):
        return [b["chat_id"] for _, b in self.calls]


async def setup(tmp_path, monkeypatch, *, enabled=True, chats=()):
    env = await make_env(tmp_path, monkeypatch)
    env.api = BotApi(monkeypatch)
    env.mails = []

    async def send_email(db, to, subject, body, html_body=None):
        env.mails.append((to, subject))

    monkeypatch.setattr(notify, "send_email", send_email)
    monkeypatch.setattr(notify, "notify_event", REAL_NOTIFY)
    as_admin(env)
    if enabled:
        r = await env.client.put("/api/settings/telegram", json={"enabled": True, "bot_token": TOKEN})
        assert r.status_code == 200, r.text
    async with dbmod.SessionLocal() as s:
        s.add(AlertRecipient(scope="tenant", scope_id=env.tenant_id, email="noc@globex.example.com"))
        s.add_all([TelegramRecipient(scope=sc, scope_id=i, chat_id=c) for sc, i, c in
                   (chats or [("tenant", env.tenant_id, "-100111")])])
        await s.commit()
    return env


async def drain():
    while alert_engine.tasks:
        await asyncio.gather(*alert_engine.tasks)


async def fire(env, title="Device DOWN: sg-db01-xcc", message="timeout", severity="critical", site_id=None,
               rule_id=None, device_id=None):
    async with dbmod.SessionLocal() as s:
        site = await s.get(Site, site_id or env.site_id)
        rule = await s.get(AlertRule, rule_id) if rule_id else None
        ev = await alert_engine.fire(s, rule, site, title, message, severity=severity, device_id=device_id)
    await drain()
    async with dbmod.SessionLocal() as s:
        return await s.get(AlertEvent, ev.id)


# ------------------------------------------------------------------ pure functions
@pytest.mark.parametrize("raw,want", [("123456789", "123456789"), (" -1001234567890 ", "-1001234567890"),
                                      ("-42", "-42"), ("@NetWatch_Alerts", "@netwatch_alerts")])
def test_chat_id_valid(raw, want):
    assert telegram.normalize_chat_id(raw) == want


@pytest.mark.parametrize("raw", ["", "0", "-", "--5", "12a", "1.5", "+5", "@", "@ab", "@1abc", "@has space",
                                 "@bad-dash", "netwatch", "https://t.me/x", "1\n2", "١٢٣", "9" * 20, "@" + "a" * 33])
def test_chat_id_invalid(raw):
    with pytest.raises(ValueError):
        telegram.normalize_chat_id(raw)


def _event(**kw):
    return AlertEvent(**{"title": "Device DOWN: fw", "message": "", "severity": "critical",
                         "created_at": datetime(2026, 12, 29, 4, 5, 6, tzinfo=timezone.utc), **kw})


def test_render_escapes_and_contains_fields():
    out = telegram.render(_event(title="PSU <b>x</b> & y", message="<script>&\"</pre>"), "A&B <Ltd>", "HK<1>",
                          "sw<01> (10.0.0.1)")
    assert out.startswith("🔴 <b>[CRITICAL] PSU &lt;b&gt;x&lt;/b&gt; &amp; y</b>")
    assert "A&amp;B &lt;Ltd&gt; / HK&lt;1&gt;" in out and "sw&lt;01&gt; (10.0.0.1)" in out
    assert "<pre>&lt;script&gt;&amp;&quot;&lt;/pre&gt;</pre>" in out
    assert "critical" in out and "2026-12-29 04:05:06 UTC" in out


def test_render_recovered_warning_and_truncation():
    assert telegram.render(_event(title="Device RECOVERED: fw", severity="info"), "T", None, None).startswith(
        "✅ <b>[RECOVERED] Device RECOVERED: fw</b>")
    assert telegram.render(_event(severity="warning"), "T", None, None).startswith("🟠 <b>[WARNING]")
    out = telegram.render(_event(message="&" * 9000), "T", "S", None)
    assert out.count("&amp;") == telegram.MAX_BODY_CHARS - 1 and out.endswith("…</pre>")  # never cut mid-entity


# ------------------------------------------------------------------ settings API
def test_token_is_encrypted_write_only_kept_and_cleared(tmp_path, monkeypatch, caplog):
    async def body():
        caplog.set_level(logging.DEBUG)
        env = await setup(tmp_path, monkeypatch, enabled=False)
        c, url = env.client, "/api/settings/telegram"
        stored = lambda: env.scalar(select(TelegramSettings.bot_token_enc))  # noqa: E731
        r = await c.get(url)
        assert r.json()["enabled"] is False and r.json()["token_set"] is False
        assert (await c.put(url, json={"enabled": True})).status_code == 400  # needs a token
        r = await c.put(url, json={"enabled": True, "bot_token": "bad-SECRETish"})
        assert r.status_code == 400 and "SECRETish" not in r.text
        r = await c.put(url, json={"enabled": True, "bot_token": f" {TOKEN} "})
        assert r.status_code == 200 and set(r.json()) == {"enabled", "token_set", "updated_at"}
        enc = await stored()
        assert TOKEN not in enc and "FAKEtoken" not in enc
        async with dbmod.SessionLocal() as s:
            assert telegram.reveal_token(await telegram.get_config(s)) == TOKEN
        for blank in (None, "", "  "):  # blank keeps the stored token
            assert (await c.put(url, json={"enabled": False, "bot_token": blank})).json()["token_set"] is True
        assert await stored() == enc
        # clear: refused while enabling, explicit otherwise; a new token in the same request wins
        assert (await c.put(url, json={"enabled": True, "clear_token": True})).status_code == 400
        assert await stored() == enc
        r = await c.put(url, json={"enabled": True, "bot_token": OTHER, "clear_token": True})
        assert r.json()["token_set"] is True and await stored() != enc
        r = await c.put(url, json={"enabled": False, "clear_token": True})
        assert r.json()["token_set"] is False and await stored() is None
        assert "FAKEtoken" not in (await c.get(url)).text
        logs = await env.all(select(AuditLog).where(AuditLog.action == "settings.telegram_update"))
        assert logs[0].detail == {"enabled": True, "token_changed": True, "token_cleared": False}
        assert logs[-1].detail == {"enabled": False, "token_changed": False, "token_cleared": True}
        assert "fake" not in json.dumps([a.detail for a in logs]).lower()

    asyncio.run(body())
    assert "FAKEtoken" not in caplog.text and "OTHERfake" not in caplog.text


def test_rbac(tmp_path, monkeypatch):
    async def body():
        env = await setup(tmp_path, monkeypatch)
        c = env.client
        rid = await env.scalar(select(TelegramRecipient.id))
        as_user(env, env.globex_viewer)
        new = {"scope": "tenant", "scope_id": env.tenant_id, "chat_id": "5"}
        for method, path, payload in (
                ("GET", "/api/settings/telegram", None), ("PUT", "/api/settings/telegram", {"enabled": False}),
                ("POST", "/api/settings/telegram/test", {"chat_id": "5"}), ("GET", "/api/telegram-recipients", None),
                ("POST", "/api/telegram-recipients", new), ("DELETE", f"/api/telegram-recipients/{rid}", None)):
            assert (await c.request(method, path, json=payload)).status_code == 403, path
        assert env.api.calls == [] and await env.scalar(select(TelegramSettings.enabled)) is True
        env.app.dependency_overrides.clear()  # anonymous
        assert (await c.get("/api/settings/telegram")).status_code == 401
        assert (await c.post("/api/settings/telegram/test", json={"chat_id": "5"})).status_code == 401

    asyncio.run(body())


def test_send_test_message(tmp_path, monkeypatch, caplog):
    async def body():
        caplog.set_level(logging.INFO)
        env = await setup(tmp_path, monkeypatch, enabled=False)
        c, url = env.client, "/api/settings/telegram/test"
        assert (await c.post(url, json={"chat_id": "5"})).status_code == 400  # no token yet
        await c.put("/api/settings/telegram", json={"enabled": False, "bot_token": TOKEN})
        assert (await c.post(url, json={"chat_id": "nope"})).status_code == 422
        r = await c.post(url, json={"chat_id": "@Ops_Channel"})  # works before notifications are enabled
        assert r.status_code == 200 and r.json()["ok"] is True
        sent_url, payload = env.api.calls[-1]
        assert sent_url == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
        assert payload["chat_id"] == "@ops_channel" and payload["parse_mode"] == "HTML"
        # an error that quotes the token is masked everywhere; one attempt only
        env.api.answers["7"] = [(401, {"ok": False, "description": f"Unauthorized bot{TOKEN}"})]
        env.api.answers["8"] = [httpx.ConnectError(f"cannot reach /bot{TOKEN}/")]
        for chat, want in (("7", "Unauthorized"), ("8", "ConnectError")):
            n = len(env.api.calls)
            r = await c.post(url, json={"chat_id": chat})
            assert r.status_code == 502 and want in r.text and "FAKEtoken" not in r.text
            assert len(env.api.calls) == n + 1
        logs = await env.all(select(AuditLog).where(AuditLog.action == "settings.telegram_test"))
        assert [a.detail["ok"] for a in logs] == [True, False, False]
        assert "FAKEtoken" not in json.dumps([a.detail for a in logs])

    asyncio.run(body())
    assert "FAKEtoken" not in caplog.text  # httpx would log the URL at INFO


def test_api_base_must_be_https(monkeypatch):
    for base, good in (("https://tg.example.com/", True), ("http://127.0.0.1:9", True), ("http://tg.example.com", False),
                       ("http://localhost.example.com", False), ("ftp://x", False), ("", False)):
        monkeypatch.setattr(get_settings(), "telegram_api_base", base)
        if good:
            assert telegram._api_base() == base.rstrip("/")
        else:
            with pytest.raises(telegram.TelegramError):
                telegram._api_base()


# ------------------------------------------------------------------ recipients + routing
def test_recipients_crud_validation_and_audit(tmp_path, monkeypatch):
    async def body():
        env = await setup(tmp_path, monkeypatch)
        c, url = env.client, "/api/telegram-recipients"
        r = await c.post(url, json={"scope": "rule", "scope_id": env.rule_id, "chat_id": "@NOC_room"})
        assert r.status_code == 201 and r.json()["chat_id"] == "@noc_room"
        dup = {"scope": "rule", "scope_id": env.rule_id, "chat_id": "@noc_ROOM"}
        assert (await c.post(url, json=dup)).status_code == 409
        assert (await c.post(url, json={**dup, "chat_id": "hello"})).status_code == 422
        assert (await c.post(url, json={**dup, "scope_id": 9999})).status_code == 400
        rows = (await c.get(url)).json()
        assert {(x["scope"], x["scope_name"], x["chat_id"]) for x in rows} == {
            ("tenant", "Globex", "-100111"), ("rule", "PSU failure", "@noc_room")}
        tid = next(x["id"] for x in rows if x["scope"] == "tenant")
        assert (await c.delete(f"{url}/{tid}")).status_code == 204
        assert (await c.delete(f"{url}/{tid}")).status_code == 404
        assert (await c.delete(f"/api/alert-rules/{env.rule_id}")).status_code == 204
        assert (await c.get(url)).json() == []  # deleted together with the rule
        assert len((await c.get("/api/recipients")).json()) == 1  # e-mail recipients untouched
        actions = [a.action for a in await env.all(select(AuditLog)) if a.action.startswith("telegram_recipient")]
        assert actions == ["telegram_recipient.create", "telegram_recipient.delete"]

    asyncio.run(body())


def test_routing_union_dedup_and_tenant_isolation(tmp_path, monkeypatch):
    async def body():
        env = await setup(tmp_path, monkeypatch, chats=[("tenant", 9999, "1")])
        async with dbmod.SessionLocal() as s:
            s.add_all([TelegramRecipient(scope=sc, scope_id=i, chat_id=c) for sc, i, c in (
                ("tenant", env.tenant_id, "-1"), ("site", env.site_id, "-1"), ("site", env.site_id, "-2"),
                ("rule", env.rule_id, "@rule_chat"), ("tenant", env.acme_id, "-9"), ("site", env.hk_id, "-8"))])
            await s.commit()
        ev = await fire(env, rule_id=env.rule_id)
        assert sorted(env.api.chats) == ["-1", "-2", "@rule_chat"]  # union, each chat once
        assert sorted(ev.telegram_notified_to) == ["-1", "-2", "@rule_chat"] and ev.telegram_error is None
        env.api.calls.clear()
        await fire(env, site_id=env.hk_id)
        assert sorted(env.api.chats) == ["-8", "-9"]

    asyncio.run(body())


# ------------------------------------------------------------------ delivery
def test_disabled_or_unrouted_sends_nothing(tmp_path, monkeypatch):
    async def body():
        env = await setup(tmp_path, monkeypatch, enabled=False)
        ev = await fire(env)
        assert env.api.calls == [] and ev.telegram_error is None and len(env.mails) == 1
        await env.client.put("/api/settings/telegram", json={"enabled": True, "bot_token": TOKEN})
        ev = await fire(env, site_id=env.hk_id)  # Acme has no chats
        assert env.api.calls == [] and ev.telegram_error is None

    asyncio.run(body())


def test_retry_backoff_429_and_permanent_errors(tmp_path, monkeypatch):
    async def body():
        env = await setup(tmp_path, monkeypatch)
        api, chat = env.api, "-100111"
        api.answers[chat] = [httpx.ReadTimeout("slow"), (502, {}), (429, {"ok": False, "parameters": {"retry_after": 17}})]
        ev = await fire(env)
        assert ev.telegram_notified_to == [chat] and len(api.calls) == 4 and api.sleeps == [1, 3, 17]
        api.calls.clear(), api.sleeps.clear()
        api.answers[chat] = [(429, {"parameters": {"retry_after": 99999}})] + [(500, {})] * 9
        ev = await fire(env)  # gives up after MAX_ATTEMPTS, retry_after is capped
        assert ev.telegram_notified_to == [] and "500" in ev.telegram_error
        assert len(api.calls) == telegram.MAX_ATTEMPTS and api.sleeps[0] == telegram.MAX_RETRY_AFTER
        api.calls.clear()
        api.answers[chat] = [(400, {"description": "Bad Request: group chat was upgraded to a supergroup chat",
                                    "parameters": {"migrate_to_chat_id": -100777}})]
        ev = await fire(env)
        assert len(api.calls) == 1 and "upgraded" in ev.telegram_error and "-100777" in ev.telegram_error

    asyncio.run(body())


def test_failures_are_isolated(tmp_path, monkeypatch, caplog):
    async def body():
        env = await setup(tmp_path, monkeypatch)
        async with dbmod.SessionLocal() as s:
            s.add(TelegramRecipient(scope="site", scope_id=env.site_id, chat_id="-222"))
            await s.commit()
        # one chat fails: the other chat and the e-mail are delivered, the alert is recorded
        env.api.answers["-222"] = [(403, {"description": f"Forbidden: bot was kicked {TOKEN}"})]
        ev = await fire(env)
        assert ev.telegram_notified_to == ["-100111"] and ev.telegram_error.startswith("-222: ")
        assert "FAKEtoken" not in ev.telegram_error
        assert ev.notified_to == ["noc@globex.example.com"] and ev.notify_error is None
        assert (await env.client.get("/api/alerts")).json()[0]["telegram_notified_to"] == ["-100111"]

        # Telegram crashes completely: e-mail still goes out
        async def boom(event_id):
            raise RuntimeError(f"unexpected {TOKEN}")

        monkeypatch.setattr(telegram, "notify_event", boom)
        ev = await fire(env)
        assert ev.notified_to == ["noc@globex.example.com"] and len(env.mails) == 2
        monkeypatch.undo()

    asyncio.run(body())
    assert "FAKEtoken" not in caplog.text and "Telegram notification crashed: RuntimeError" in caplog.text


def test_slow_telegram_does_not_delay_email_and_smtp_failure_does_not_block_telegram(tmp_path, monkeypatch):
    async def body():
        env = await setup(tmp_path, monkeypatch)
        release = asyncio.Event()

        async def hang(_):
            await release.wait()

        monkeypatch.setattr(telegram, "_sleep", hang)
        env.api.answers["-100111"] = [(500, {})]
        async with dbmod.SessionLocal() as s:
            ev = await alert_engine.fire(s, None, await s.get(Site, env.site_id), "Device DOWN: x", "m")
        for _ in range(200):
            await asyncio.sleep(0.01)
            async with dbmod.SessionLocal() as s:
                row = await s.get(AlertEvent, ev.id)
            if row.notified_to:
                break
        assert row.notified_to and not row.telegram_notified_to  # mailed while Telegram is still backing off
        release.set()
        await drain()

        async def smtp_down(*a, **k):
            raise RuntimeError("smtp down")

        monkeypatch.setattr(notify, "send_email", smtp_down)
        ev = await fire(env)
        assert ev.notify_error == "smtp down" and ev.telegram_notified_to == ["-100111"]

    asyncio.run(body())


def test_flapping_device_is_debounced_by_rule_cooldown(tmp_path, monkeypatch):
    """SAICSCUAT-idrac case: a device flapping up / down must not spam the chat."""
    async def body():
        env = await setup(tmp_path, monkeypatch)
        async with dbmod.SessionLocal() as s:
            site, dev = await s.get(Site, env.site_id), await s.get(Device, env.device_id)
            for _ in range(10):
                await alert_engine.on_device_status(s, site, dev, "up", "down")
                await alert_engine.on_device_status(s, site, dev, "down", "up")
            await drain()
        texts = [b["text"] for _, b in env.api.calls]
        assert len(texts) == 2 and len(env.mails) == 2  # one DOWN + one RECOVERED per cooldown window
        assert any("Device DOWN" in t for t in texts) and any(t.startswith("✅ <b>[RECOVERED]") for t in texts)
        assert all("sg-db01-xcc (10.89.0.22)" in t and "Globex / SG-DC1" in t for t in texts)

    asyncio.run(body())


def test_undecryptable_token_is_reported(tmp_path, monkeypatch):
    async def body():
        env = await setup(tmp_path, monkeypatch)
        monkeypatch.setattr(get_settings(), "secret", "rotated")
        ev = await fire(env)
        assert env.api.calls == [] and "enter it again" in ev.telegram_error and ev.notified_to

    asyncio.run(body())


# ------------------------------------------------------------------ migration
def test_migration_is_additive_and_idempotent(tmp_path, monkeypatch):
    async def body():
        env = await make_env(tmp_path, monkeypatch)
        async with dbmod.SessionLocal() as s:
            s.add(AlertEvent(tenant_id=env.tenant_id, title="old", notified_to=["a@example.com"]))
            await s.commit()
        async with dbmod.engine.begin() as conn:  # back to the previous release's schema
            for stmt in ("ALTER TABLE alert_events DROP COLUMN telegram_notified_to",
                         "ALTER TABLE alert_events DROP COLUMN telegram_error",
                         "DROP TABLE telegram_settings", "DROP TABLE telegram_recipients"):
                await conn.execute(text(stmt))
        for expected in (["alert_events.telegram_notified_to", "alert_events.telegram_error"], []):
            async with dbmod.engine.begin() as conn:
                await conn.run_sync(dbmod.Base.metadata.create_all)
                assert await conn.run_sync(migrate) == expected
        async with dbmod.engine.connect() as conn:
            names = await conn.run_sync(lambda c: inspect(c).get_table_names())
        assert {"telegram_settings", "telegram_recipients"} <= set(names)
        row = (await env.client.get("/api/alerts")).json()[0]
        assert (row["title"], row["notified_to"], row["telegram_notified_to"]) == ("old", ["a@example.com"], [])

    asyncio.run(body())
