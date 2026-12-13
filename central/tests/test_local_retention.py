"""Centrally managed local-log retention per site: migration, admin API + audit, viewer scoping,
delivery in the collector config and the values the collector reports back in its heartbeat."""
import asyncio

from sqlalchemy import select, text

from app import db as dbmod
from app.migrate import migrate
from app.models import AuditLog, Site, Tenant, User
from app.security import current_user

from .test_upload_logs import Env

R = "/api/sites/{}/local-log-retention"


def test_migration_adds_nullable_retention_columns_without_touching_data(tmp_path):
    async def body():
        dbmod.configure_engine(f"sqlite+aiosqlite:///{tmp_path}/m.db")
        async with dbmod.engine.begin() as conn:
            await conn.run_sync(dbmod.Base.metadata.create_all)
            await conn.execute(text("INSERT INTO tenants (name, retention_days, upload_logs, created_at) "
                                    "VALUES ('Old Co', 30, 0, '2026-01-01')"))
            await conn.execute(text("INSERT INTO sites (tenant_id, name, location, config_version, created_at) "
                                    "VALUES (1, 'OLD-DC', 'HK', 7, '2026-01-01')"))
            for col in ("local_log_retention_days", "local_log_max_rows"):  # previous release
                await conn.execute(text(f"ALTER TABLE sites DROP COLUMN {col}"))
        async with dbmod.engine.begin() as conn:
            added = await conn.run_sync(migrate)
        assert sorted(added) == ["sites.local_log_max_rows", "sites.local_log_retention_days"]
        async with dbmod.engine.begin() as conn:
            assert await conn.run_sync(migrate) == []  # idempotent
        async with dbmod.SessionLocal() as s:
            site = (await s.execute(select(Site))).scalar_one()
            assert (site.name, site.location, site.config_version) == ("OLD-DC", "HK", 7)  # data kept
            assert site.local_log_retention_days is None and site.local_log_max_rows is None  # = collector default

    asyncio.run(body())


def test_admin_api_audit_and_collector_delivery(tmp_path, monkeypatch):
    async def body():
        env = Env(tmp_path, monkeypatch)
        await env.setup(tenant_upload=False, site_upload=None)
        c, sid = env.client, env.site_id
        cfg = (await c.get("/agent/v1/config")).json()
        assert cfg["local_log_retention"] == {"days": None, "max_rows": None}
        v0 = cfg["config_version"]

        r = await c.put(R.format(sid), json={"local_log_retention_days": 7, "local_log_max_rows": 50_000})
        assert r.status_code == 200, r.text
        assert r.json()["local_log_retention_days"] == 7 and r.json()["local_log_max_rows"] == 50_000
        cfg = (await c.get("/agent/v1/config")).json()
        assert cfg["local_log_retention"] == {"days": 7, "max_rows": 50_000} and cfg["config_version"] == v0 + 1

        # omitted field = keep; null = back to the collector default
        r = await c.put(R.format(sid), json={"local_log_retention_days": None})
        assert r.json()["local_log_retention_days"] is None and r.json()["local_log_max_rows"] == 50_000
        # no change: no audit row, no config bump
        await c.put(R.format(sid), json={"local_log_max_rows": 50_000})
        assert (await c.get("/agent/v1/config")).json()["config_version"] == v0 + 2

        audits = await env.all(select(AuditLog).where(AuditLog.action == "site.local_log_retention")
                               .order_by(AuditLog.id))
        assert [a.detail for a in audits] == [
            {"site": "SG-DC1", "local_log_retention_days": {"old": None, "new": 7},
             "local_log_max_rows": {"old": None, "new": 50_000}},
            {"site": "SG-DC1", "local_log_retention_days": {"old": 7, "new": None}},
        ]

        # bounds
        for bad in ({"local_log_retention_days": 0}, {"local_log_retention_days": 3651},
                    {"local_log_max_rows": 9_999}, {"local_log_max_rows": 100_000_001}):
            assert (await c.put(R.format(sid), json=bad)).status_code == 422
        for ok in ({"local_log_retention_days": 1}, {"local_log_retention_days": 3650},
                   {"local_log_max_rows": 10_000}, {"local_log_max_rows": 100_000_000}):
            assert (await c.put(R.format(sid), json=ok)).status_code == 200

        # the Settings -> Sites form goes through PUT /api/sites/{id}; changes audited with old/new
        r = await c.put(f"/api/sites/{sid}", json={"tenant_id": env.tenant_id, "name": "SG-DC1",
                                                   "local_log_retention_days": 14, "local_log_max_rows": None})
        assert r.json()["local_log_retention_days"] == 14 and r.json()["local_log_max_rows"] is None
        a = (await env.all(select(AuditLog).where(AuditLog.action == "site.update")))[-1]
        assert a.detail["local_log_retention"] == {"local_log_retention_days": {"old": 3650, "new": 14},
                                                   "local_log_max_rows": {"old": 100_000_000, "new": None}}
        # a site update that omits the fields (older UI / API client) keeps them
        r = await c.put(f"/api/sites/{sid}", json={"tenant_id": env.tenant_id, "name": "SG-DC1"})
        assert r.json()["local_log_retention_days"] == 14

        # collector reports its effective values in the heartbeat -> shown per site
        await c.post("/agent/v1/heartbeat", json={"version": "0.3.0", "stats": {
            "local_log_retention_days": 14, "local_log_max_rows": 2_000_000, "local_log_retention_source": "central"}})
        rep = (await c.get(R.format(sid))).json()["reported"]
        assert rep[0]["retention_days"] == 14 and rep[0]["max_rows"] == 2_000_000 and rep[0]["source"] == "central"
        site = next(s for s in (await c.get("/api/sites")).json() if s["id"] == sid)
        assert site["local_log_retention_reported"][0]["retention_days"] == 14

    asyncio.run(body())


def test_viewer_read_own_tenant_only_and_cannot_write(tmp_path, monkeypatch):
    async def body():
        env = Env(tmp_path, monkeypatch)
        await env.setup(tenant_upload=False, site_upload=None)
        async with dbmod.SessionLocal() as s:
            other = Tenant(name="Acme")
            s.add(other)
            await s.flush()
            hk = Site(tenant_id=other.id, name="HK-DC1", local_log_retention_days=9)
            viewer = User(email="viewer@globex.example.com", password_hash="x", role="viewer",
                          tenant_id=env.tenant_id)
            s.add_all([hk, viewer])
            await s.commit()
            hk_id, vid = hk.id, viewer.id

        async def _viewer():
            async with dbmod.SessionLocal() as s:
                return await s.get(User, vid)
        env.app.dependency_overrides[current_user] = _viewer
        c = env.client
        assert (await c.get(R.format(env.site_id))).status_code == 200
        assert (await c.get(R.format(hk_id))).status_code == 404  # other tenant
        assert (await c.put(R.format(env.site_id), json={"local_log_retention_days": 3})).status_code == 403
        r = await c.put(f"/api/sites/{env.site_id}", json={"tenant_id": env.tenant_id, "name": "SG-DC1",
                                                           "local_log_retention_days": 3})
        assert r.status_code == 403
        sites = (await c.get("/api/sites")).json()
        assert [s["name"] for s in sites] == ["SG-DC1"] and sites[0]["local_log_retention_days"] is None

    asyncio.run(body())
