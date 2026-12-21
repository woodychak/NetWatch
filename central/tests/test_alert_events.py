"""Alert events page API: filters on GET /api/alerts, bulk acknowledge and bulk delete (admin only,
tenant isolation for viewers). Runs the real routers against SQLite (same harness as test_assets)."""
import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app import db as dbmod
from app.models import AlertEvent, AuditLog, Site
from app.schemas import MAX_BULK_ALERT_IDS

from .test_assets import as_admin, as_user, make_env


async def seed_alerts(env):
    now = datetime.now(timezone.utc)
    async with dbmod.SessionLocal() as s:
        sg2 = Site(tenant_id=env.tenant_id, name="SG-DC2")
        s.add(sg2)
        await s.flush()
        rows = [
            # Globex / SG-DC1
            AlertEvent(tenant_id=env.tenant_id, site_id=env.site_id, device_id=env.device_id, severity="critical",
                       title="PSU failure on sg-db01-xcc", message="PSU 2 lost input power (10.89.0.22)"),
            AlertEvent(tenant_id=env.tenant_id, site_id=env.site_id, device_id=env.device_id, severity="warning",
                       title="Device DOWN: sg-db01-xcc", message="unreachable for 5m"),
            # Globex / SG-DC2
            AlertEvent(tenant_id=env.tenant_id, site_id=sg2.id, severity="info",
                       title="Website recovered: intranet", message="HTTP 200 100%_done"),
            # Acme / HK-DC1
            AlertEvent(tenant_id=env.acme_id, site_id=env.hk_id, severity="critical",
                       title="PSU failure on hk-fw01", message="PSU 1 failed (10.20.0.1)"),
            AlertEvent(tenant_id=env.acme_id, site_id=env.hk_id, severity="warning",
                       title="Collector offline: collector-hk", message=""),
        ]
        for i, r in enumerate(rows):
            r.created_at = now - timedelta(minutes=i)
        s.add_all(rows)
        await s.commit()
        env.sg2_id = sg2.id
        env.alert_ids = [r.id for r in rows]
    return env.alert_ids


def titles(resp):
    assert resp.status_code == 200, resp.text
    return [e["title"] for e in resp.json()]


def test_alert_filters_and_viewer_isolation(tmp_path, monkeypatch):
    async def body():
        env = await make_env(tmp_path, monkeypatch)
        ids = await seed_alerts(env)
        c = env.client
        as_admin(env)
        assert len(titles(await c.get("/api/alerts"))) == 5
        # q: case-insensitive substring over title and message
        assert titles(await c.get("/api/alerts", params={"q": "psu FAILURE"})) == [
            "PSU failure on sg-db01-xcc", "PSU failure on hk-fw01"]
        assert titles(await c.get("/api/alerts", params={"q": "10.89.0.22"})) == ["PSU failure on sg-db01-xcc"]
        assert titles(await c.get("/api/alerts", params={"q": "100%_"})) == ["Website recovered: intranet"]
        assert titles(await c.get("/api/alerts", params={"q": "psu%xcc"})) == []  # LIKE wildcards are literal
        assert len(titles(await c.get("/api/alerts", params={"q": "   "}))) == 5  # blank = no filter
        # severity
        assert titles(await c.get("/api/alerts", params={"severity": "critical"})) == [
            "PSU failure on sg-db01-xcc", "PSU failure on hk-fw01"]
        assert (await c.get("/api/alerts", params={"severity": "bogus"})).status_code == 422
        # tenant / site / device, combined with other filters
        assert len(titles(await c.get("/api/alerts", params={"tenant_id": env.acme_id}))) == 2
        assert titles(await c.get("/api/alerts", params={"site_id": env.sg2_id})) == ["Website recovered: intranet"]
        assert titles(await c.get("/api/alerts", params={"device_id": env.device_id, "severity": "warning"})) == [
            "Device DOWN: sg-db01-xcc"]
        assert titles(await c.get("/api/alerts", params={"tenant_id": env.tenant_id, "q": "psu"})) == [
            "PSU failure on sg-db01-xcc"]
        # unacked + limit still work
        await c.post(f"/api/alerts/{ids[0]}/ack")
        assert "PSU failure on sg-db01-xcc" not in titles(await c.get("/api/alerts", params={"unacked": "true"}))
        assert len(titles(await c.get("/api/alerts", params={"limit": 2}))) == 2
        assert len(titles(await c.get("/api/alerts", params={"limit": 10000}))) == 5  # clamped to 500

        # viewer: strictly own tenant, a tenant_id / site_id of another tenant cannot widen the scope
        as_user(env, env.globex_viewer)
        assert len(titles(await c.get("/api/alerts"))) == 3
        assert len(titles(await c.get("/api/alerts", params={"tenant_id": env.acme_id}))) == 3  # ignored
        assert titles(await c.get("/api/alerts", params={"site_id": env.hk_id})) == []
        assert titles(await c.get("/api/alerts", params={"q": "psu"})) == ["PSU failure on sg-db01-xcc"]
        assert titles(await c.get("/api/alerts", params={"severity": "info"})) == ["Website recovered: intranet"]
        as_user(env, env.acme_viewer)
        assert titles(await c.get("/api/alerts", params={"q": "psu"})) == ["PSU failure on hk-fw01"]

    asyncio.run(body())


def test_bulk_acknowledge(tmp_path, monkeypatch):
    async def body():
        env = await make_env(tmp_path, monkeypatch)
        ids = await seed_alerts(env)
        c = env.client
        # viewers cannot bulk-ack, not even their own tenant's alerts
        as_user(env, env.globex_viewer)
        r = await c.post("/api/alerts/ack", json={"ids": ids[:3]})
        assert r.status_code == 403
        async with dbmod.SessionLocal() as s:
            assert not any((await s.execute(select(AlertEvent.acknowledged))).scalars())

        as_admin(env)
        await c.post(f"/api/alerts/{ids[1]}/ack")  # single-ack route still works next to /alerts/ack
        r = await c.post("/api/alerts/ack", json={"ids": [ids[0], ids[1], ids[3], ids[0], 99999]})
        assert r.status_code == 200, r.text
        assert r.json()["acknowledged"] == 2  # ids[1] was already acked, 99999 does not exist, dupes once
        async with dbmod.SessionLocal() as s:
            rows = {e.id: e for e in (await s.execute(select(AlertEvent))).scalars()}
            assert rows[ids[0]].acknowledged and rows[ids[0]].acknowledged_by == "admin@netwatch.example.com"
            assert rows[ids[3]].acknowledged
            assert not rows[ids[2]].acknowledged and not rows[ids[4]].acknowledged
            log = (await s.execute(select(AuditLog).where(AuditLog.action == "alert.ack")
                                   .order_by(AuditLog.id.desc()))).scalars().first()
            assert log.detail["count"] == 2 and sorted(log.detail["ids"]) == sorted([ids[0], ids[3]])
        # validation: empty list and too many ids
        assert (await c.post("/api/alerts/ack", json={"ids": []})).status_code == 422
        too_many = list(range(1, MAX_BULK_ALERT_IDS + 2))
        assert (await c.post("/api/alerts/ack", json={"ids": too_many})).status_code == 422

    asyncio.run(body())


def test_bulk_delete(tmp_path, monkeypatch):
    async def body():
        env = await make_env(tmp_path, monkeypatch)
        ids = await seed_alerts(env)
        c = env.client
        as_user(env, env.acme_viewer)
        assert (await c.post("/api/alerts/delete", json={"ids": ids})).status_code == 403
        async with dbmod.SessionLocal() as s:
            assert len((await s.execute(select(AlertEvent.id))).scalars().all()) == 5

        as_admin(env)
        r = await c.post("/api/alerts/delete", json={"ids": [ids[0], ids[3], 424242]})
        assert r.status_code == 200, r.text
        assert r.json()["deleted"] == 2
        async with dbmod.SessionLocal() as s:
            left = set((await s.execute(select(AlertEvent.id))).scalars())
            assert left == {ids[1], ids[2], ids[4]}
            log = (await s.execute(select(AuditLog).where(AuditLog.action == "alert.delete"))).scalar_one()
            assert log.detail == {"count": 2, "ids": sorted([ids[0], ids[3]])}
            assert log.user_email == "admin@netwatch.example.com"
        # deleting again is a no-op, not an error
        r = await c.post("/api/alerts/delete", json={"ids": [ids[0]]})
        assert r.status_code == 200 and r.json()["deleted"] == 0
        assert (await c.post("/api/alerts/delete", json={"ids": list(range(MAX_BULK_ALERT_IDS + 1))})).status_code == 422
        assert (await c.post("/api/alerts/delete", json={"ids": ["x"]})).status_code == 422
        # viewer listing after the delete still only sees its own tenant
        as_user(env, env.globex_viewer)
        assert titles(await c.get("/api/alerts")) == ["Device DOWN: sg-db01-xcc", "Website recovered: intranet"]

    asyncio.run(body())
