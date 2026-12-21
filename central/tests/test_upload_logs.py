"""upload_logs (local-only log mode): migration, tenant/site API, collector config, ingest guard and
collector-side alerts. Runs the real FastAPI routers against SQLite with ClickHouse/e-mail stubbed."""
import asyncio
from datetime import datetime, timezone

import httpx
from sqlalchemy import select, text

from app import clickhouse, db as dbmod, notify, status as status_mod
from app.alerting import engine as alert_engine
from app.migrate import migrate
from app.models import (Agent, AlertEvent, AlertRule, Device, Site, Tenant, User, resolve_upload_logs)
from app.routers.agent_api import current_agent
from app.security import current_user

NOW = datetime.now(timezone.utc).isoformat()


def test_resolve_upload_logs():
    assert resolve_upload_logs(None, True) is True
    assert resolve_upload_logs(None, False) is False
    assert resolve_upload_logs(True, False) is True
    assert resolve_upload_logs(False, True) is False


# ---------------------------------------------------------------- harness
class Env:
    def __init__(self, tmp_path, monkeypatch):
        self.url = f"sqlite+aiosqlite:///{tmp_path}/t.db"
        self.logs_inserted: list = []
        self.monkeypatch = monkeypatch

        async def insert_logs(rows):
            self.logs_inserted.extend(rows)

        async def insert_url_checks(rows):
            pass

        async def no_mail(event_id):
            pass

        monkeypatch.setattr(clickhouse, "insert_logs", insert_logs)
        monkeypatch.setattr(clickhouse, "insert_url_checks", insert_url_checks)
        monkeypatch.setattr(notify, "notify_event", no_mail)
        alert_engine.invalidate()
        alert_engine._seen_events.clear()
        alert_engine._last_fired.clear()
        status_mod.reset()

    async def setup(self, *, tenant_upload: bool, site_upload: bool | None):
        dbmod.configure_engine(self.url)
        async with dbmod.engine.begin() as conn:
            await conn.run_sync(dbmod.Base.metadata.create_all)
            await conn.run_sync(migrate)
        async with dbmod.SessionLocal() as s:
            t = Tenant(name="Globex", upload_logs=tenant_upload)
            s.add(t)
            await s.flush()
            site = Site(tenant_id=t.id, name="SG-DC1", upload_logs=site_upload)
            s.add(site)
            await s.flush()
            s.add(Device(site_id=site.id, name="sg-db01-xcc", ip="10.89.0.22", vendor="lenovo"))
            agent = Agent(site_id=site.id, name="collector-sg", status="online")
            admin = User(email="admin@netwatch.example.com", password_hash="x", role="admin")
            rule = AlertRule(name="PSU failure", rule_type="keyword", keyword="PSU failure", severity="critical")
            other = AlertRule(name="Device offline", rule_type="device_offline")
            s.add_all([agent, admin, rule, other])
            await s.commit()
            self.tenant_id, self.site_id, self.agent_id, self.rule_id = t.id, site.id, agent.id, rule.id
            self.admin_id = admin.id

        from app.main import create_app

        app = self.app = create_app()

        from fastapi import Depends

        async def _agent(db=Depends(dbmod.get_db)):  # same request session, like the real dependency
            return await db.get(Agent, self.agent_id)

        async def _admin():
            async with dbmod.SessionLocal() as s:
                return await s.get(User, self.admin_id)

        app.dependency_overrides[current_agent] = _agent  # mTLS is tested end-to-end elsewhere
        app.dependency_overrides[current_user] = _admin
        # no lifespan: no postgres/clickhouse/background jobs
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    async def scalar(self, q):
        async with dbmod.SessionLocal() as s:
            return (await s.execute(q)).scalar()

    async def all(self, q):
        async with dbmod.SessionLocal() as s:
            return (await s.execute(q)).scalars().all()


def batch(n_logs=3):
    return {
        "logs": [{"ts": NOW, "source_ip": "10.89.0.22", "hostname": "sg-db01-xcc", "app_name": "XCC",
                  "severity": 2, "message": f"PSU failure: PSU {i} lost input power"} for i in range(n_logs)],
        "metrics": [{"device_id": 1, "ts": NOW, "source": "redfish", "reachable": True, "data": {"health": "OK"}}],
    }


# ---------------------------------------------------------------- migration
def test_migration_adds_columns_idempotently_and_backfills_existing_tenants(tmp_path):
    async def body():
        dbmod.configure_engine(f"sqlite+aiosqlite:///{tmp_path}/m.db")
        async with dbmod.engine.begin() as conn:
            await conn.run_sync(dbmod.Base.metadata.create_all)
            # simulate a database created by the previous release (no new columns)
            await conn.execute(text("INSERT INTO tenants (name, retention_days, upload_logs, created_at) "
                                    "VALUES ('Old Co', 30, 0, '2026-01-01')"))
            await conn.execute(text("INSERT INTO sites (tenant_id, name, location, config_version, created_at) "
                                    "VALUES (1, 'OLD-DC', '', 1, '2026-01-01')"))
            for table, col in (("tenants", "upload_logs"), ("sites", "upload_logs"), ("alert_events", "origin")):
                await conn.execute(text(f"ALTER TABLE {table} DROP COLUMN {col}"))
        async with dbmod.engine.begin() as conn:
            added = await conn.run_sync(migrate)
        assert sorted(added) == ["alert_events.origin", "sites.upload_logs", "tenants.upload_logs"]
        async with dbmod.engine.begin() as conn:
            assert await conn.run_sync(migrate) == []  # second start: no-op
        async with dbmod.SessionLocal() as s:
            old = (await s.execute(select(Tenant))).scalar_one()
            assert old.upload_logs is True  # existing tenant keeps uploading after the upgrade
            site = (await s.execute(select(Site))).scalar_one()
            assert site.upload_logs is None and site.effective_upload_logs(old) is True
            s.add(Tenant(name="New Co"))
            await s.commit()
            new = (await s.execute(select(Tenant).where(Tenant.name == "New Co"))).scalar_one()
            assert new.upload_logs is False  # new tenants are local-only by default

    asyncio.run(body())


# ---------------------------------------------------------------- tenant / site API
def test_tenant_and_site_api_expose_modes(tmp_path, monkeypatch):
    async def body():
        env = Env(tmp_path, monkeypatch)
        await env.setup(tenant_upload=False, site_upload=None)
        c = env.client
        r = await c.post("/api/tenants", json={"name": "Initech"})
        assert r.status_code == 201 and r.json()["upload_logs"] is False  # privacy-first default

        sites = (await c.get("/api/sites")).json()
        sg = next(s for s in sites if s["name"] == "SG-DC1")
        assert sg["upload_logs"] is None and sg["effective_upload_logs"] is False
        v0 = sg["config_version"]

        # tenant switches to upload -> inheriting site follows, collector config bumped
        r = await c.put(f"/api/tenants/{env.tenant_id}", json={"name": "Globex", "upload_logs": True})
        assert r.json()["upload_logs"] is True
        sg = next(s for s in (await c.get("/api/sites")).json() if s["name"] == "SG-DC1")
        assert sg["effective_upload_logs"] is True and sg["config_version"] == v0 + 1

        # site override local-only wins over tenant
        r = await c.put(f"/api/sites/{env.site_id}",
                        json={"tenant_id": env.tenant_id, "name": "SG-DC1", "upload_logs": False})
        assert r.json()["upload_logs"] is False and r.json()["effective_upload_logs"] is False
        assert r.json()["config_version"] == v0 + 2

        # an update that omits upload_logs (e.g. old client renaming) keeps the current modes
        r = await c.put(f"/api/sites/{env.site_id}", json={"tenant_id": env.tenant_id, "name": "SG-DC1"})
        assert r.json()["upload_logs"] is False and r.json()["config_version"] == v0 + 2
        r = await c.put(f"/api/tenants/{env.tenant_id}", json={"name": "Globex Ltd"})
        assert r.json()["upload_logs"] is True

        agents = (await c.get("/api/agents")).json()
        assert agents[0]["effective_upload_logs"] is False
        audit = await env.scalar(text("SELECT count(*) FROM audit_logs WHERE action='site.update' "
                                      "AND detail LIKE '%upload_logs_from%'"))
        assert audit == 1  # mode changes are audited with the previous value

    asyncio.run(body())


# ---------------------------------------------------------------- upload_logs = false
def test_local_only_site_config_ingest_and_collector_alerts(tmp_path, monkeypatch):
    async def body():
        env = Env(tmp_path, monkeypatch)
        await env.setup(tenant_upload=False, site_upload=None)
        c = env.client

        cfg = (await c.get("/agent/v1/config")).json()
        assert cfg["upload_logs"] is False
        assert cfg["keyword_rules"] == [{"id": env.rule_id, "name": "PSU failure", "keyword": "PSU failure",
                                         "max_severity": None, "cooldown_seconds": 300}]

        # defence in depth: raw logs from a local-only site are discarded; status still processed
        r = (await c.post("/agent/v1/ingest", json=batch(3))).json()
        assert r["upload_logs"] is False and r["logs_dropped"] == 3 and "discarded" in r["detail"]
        assert r["accepted"]["logs"] == 0 and r["accepted"]["metrics"] == 1
        assert env.logs_inserted == []  # ClickHouse received 0 raw logs
        dev = (await env.all(select(Device)))[0]
        assert dev.status == "up"
        # ... and no central keyword alert could fire from them
        assert await env.scalar(select(AlertEvent.id)) is None

        # collector-side keyword match -> alert event + e-mail, without any log text
        alert = {"event_id": "evt-0001-abcd", "rule_id": env.rule_id, "ts": NOW, "source_ip": "10.89.0.22",
                 "hostname": "sg-db01-xcc", "app_name": "XCC", "severity": 2, "match_count": 2}
        r = (await c.post("/agent/v1/alerts", json={"alerts": [alert]})).json()
        assert r == {"accepted": 1, "duplicate": 0, "ignored": 0}
        ev = (await env.all(select(AlertEvent)))[0]
        assert ev.origin == "collector" and ev.rule_id == env.rule_id and ev.severity == "critical"
        assert ev.device_id == dev.id and ev.title == "PSU failure on sg-db01-xcc (10.89.0.22) (2 matches)"
        assert "lost input power" not in ev.message and "local-only" in ev.message

        # retransmission (at-least-once) is ignored; unknown / non-keyword rules are ignored
        r = (await c.post("/agent/v1/alerts", json={"alerts": [
            alert, alert | {"event_id": "evt-0002-abcd", "rule_id": 999},
        ]})).json()
        assert r == {"accepted": 0, "duplicate": 1, "ignored": 1}
        assert len(await env.all(select(AlertEvent))) == 1

        # the endpoint does not accept log text at all
        r = await c.post("/agent/v1/alerts", json={"alerts": [alert | {"event_id": "evt-3-abcdef",
                                                                       "message": "PSU failure secret"}]})
        assert r.status_code == 200
        ev = (await env.all(select(AlertEvent).order_by(AlertEvent.id.desc())))[0]
        assert "secret" not in ev.message

    asyncio.run(body())


# ---------------------------------------------------------------- upload_logs = true
def test_upload_site_keeps_original_behaviour(tmp_path, monkeypatch):
    async def body():
        env = Env(tmp_path, monkeypatch)
        await env.setup(tenant_upload=False, site_upload=True)  # site override: upload
        c = env.client
        assert (await c.get("/agent/v1/config")).json()["upload_logs"] is True
        r = (await c.post("/agent/v1/ingest", json=batch(3))).json()
        assert r["upload_logs"] is True and "logs_dropped" not in r and r["accepted"]["logs"] == 3
        assert len(env.logs_inserted) == 3 and "PSU failure" in env.logs_inserted[0][10]
        await asyncio.sleep(0)
        events = await env.all(select(AlertEvent))
        assert len(events) == 1 and events[0].origin == "central"  # central keyword matching as before
        assert "lost input power" in events[0].message

    asyncio.run(body())


def test_keyword_rule_change_bumps_collector_config(tmp_path, monkeypatch):
    async def body():
        env = Env(tmp_path, monkeypatch)
        await env.setup(tenant_upload=False, site_upload=None)
        c = env.client
        v0 = await env.scalar(select(Site.config_version))
        r = await c.post("/api/alert-rules", json={"name": "Fan", "rule_type": "keyword", "keyword": "fan fail"})
        assert r.status_code == 201
        assert await env.scalar(select(Site.config_version)) == v0 + 1
        cfg = (await c.get("/agent/v1/config")).json()
        assert {k["keyword"] for k in cfg["keyword_rules"]} == {"PSU failure", "fan fail"}
        # non-keyword rules don't touch collector config
        await c.post("/api/alert-rules", json={"name": "Web", "rule_type": "website_down"})
        assert await env.scalar(select(Site.config_version)) == v0 + 1

    asyncio.run(body())
