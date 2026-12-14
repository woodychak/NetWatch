"""Per-site host mappings: validation, hosts-file parsing, admin CRUD + import with audit (old/new),
viewer scoping, delivery in the collector config and the applied version reported in the heartbeat."""
import asyncio

import pytest
from sqlalchemy import select, text

from app import db as dbmod
from app.hostmap import MAX_ENTRIES, normalize_hostname, normalize_ip, parse_hosts_file
from app.migrate import migrate
from app.models import AuditLog, Site, SiteHostMapping, Tenant, User
from app.security import current_user

from .test_upload_logs import Env

H = "/api/sites/{}/hosts"


def test_validation():
    assert normalize_hostname(" Intranet.Example.TEST. ") == "intranet.example.test"
    assert normalize_hostname("db01") == "db01"
    for bad in ("", "-bad.example", "bad-.example", "a..b", "under_score.example", "a" * 64 + ".x",
                "10.0.0.1", "host.123", "sp ace", "x" * 254):
        with pytest.raises(ValueError):
            normalize_hostname(bad)
    assert normalize_ip(" 10.89.0.30 ") == "10.89.0.30"
    assert normalize_ip("2001:DB8:0:0::1") == "2001:db8::1"
    assert normalize_ip("[::1]") == "::1"
    for bad in ("10.0.0.256", "example.com", "", "fe80::1%eth0"):
        with pytest.raises(ValueError):
            normalize_ip(bad)


def test_parse_windows_hosts_file():
    text_ = """# Copyright (c) 1993-2009 Microsoft Corp.
#
#      102.54.94.97     rhino.acme.com          # source server

10.89.0.30   shop.example.test   www.shop.example.test   # web farm VIP
\t2001:db8::10\tv6.example.test
10.89.0.31 SHOP.example.test
999.1.1.1 broken.example.test
10.89.0.32
10.89.0.33 bad_name.example.test ok.example.test
"""
    entries, problems = parse_hosts_file(text_)
    assert entries == [
        {"hostname": "shop.example.test", "ip": "10.89.0.30", "note": "web farm VIP"},
        {"hostname": "www.shop.example.test", "ip": "10.89.0.30", "note": "web farm VIP"},
        {"hostname": "v6.example.test", "ip": "2001:db8::10", "note": ""},
        {"hostname": "ok.example.test", "ip": "10.89.0.33", "note": ""},
    ]
    assert [(p["line"], p["error"].split(" ")[0]) for p in problems] == [
        (7, "duplicate"), (8, "invalid"), (9, "expected:"), (10, "invalid")]


def test_migration_creates_table_and_version_column_keeping_data(tmp_path):
    async def body():
        dbmod.configure_engine(f"sqlite+aiosqlite:///{tmp_path}/m.db")
        async with dbmod.engine.begin() as conn:
            await conn.run_sync(dbmod.Base.metadata.create_all)
            await conn.execute(text("INSERT INTO tenants (name, retention_days, upload_logs, created_at) "
                                    "VALUES ('Old Co', 30, 0, '2026-01-01')"))
            await conn.execute(text("INSERT INTO sites (tenant_id, name, location, config_version, created_at) "
                                    "VALUES (1, 'OLD-DC', 'HK', 7, '2026-01-01')"))
            await conn.execute(text("DROP TABLE site_host_mappings"))  # previous release
            await conn.execute(text("ALTER TABLE sites DROP COLUMN host_map_version"))
        async with dbmod.engine.begin() as conn:  # what init_db does on start
            await conn.run_sync(dbmod.Base.metadata.create_all)
            assert await conn.run_sync(migrate) == ["sites.host_map_version"]
            assert await conn.run_sync(migrate) == []
        async with dbmod.SessionLocal() as s:
            site = (await s.execute(select(Site))).scalar_one()
            assert (site.name, site.config_version, site.host_map_version) == ("OLD-DC", 7, 0)
            assert (await s.execute(select(SiteHostMapping))).first() is None

    asyncio.run(body())


def test_admin_crud_import_audit_and_collector_delivery(tmp_path, monkeypatch):
    async def body():
        env = Env(tmp_path, monkeypatch)
        await env.setup(tenant_upload=False, site_upload=None)
        c, sid = env.client, env.site_id
        cfg = (await c.get("/agent/v1/config")).json()
        assert cfg["host_mappings"] == {"version": 0, "entries": []}
        v0 = cfg["config_version"]

        r = await c.post(H.format(sid), json={"hostname": "Shop.Example.TEST", "ip": "10.89.0.30", "note": "VIP"})
        assert r.status_code == 201, r.text
        hid = r.json()["id"]
        assert r.json()["hostname"] == "shop.example.test"
        assert (await c.post(H.format(sid), json={"hostname": "shop.example.test", "ip": "10.0.0.1"})).status_code == 409
        assert (await c.post(H.format(sid), json={"hostname": "bad_host", "ip": "10.0.0.1"})).status_code == 422
        assert (await c.post(H.format(sid), json={"hostname": "ok.example.test", "ip": "300.0.0.1"})).status_code == 422

        r = await c.put(H.format(sid) + f"/{hid}", json={"hostname": "shop.example.test", "ip": "2001:db8::30",
                                                          "note": "VIP v6"})
        assert r.json()["ip"] == "2001:db8::30"
        cfg = (await c.get("/agent/v1/config")).json()
        assert cfg["host_mappings"] == {"version": 2, "entries": [{"hostname": "shop.example.test",
                                                                   "ip": "2001:db8::30"}]}
        assert cfg["config_version"] == v0 + 2

        # paste hosts file: dry run previews, then merge
        paste = "10.89.0.31 api.example.test   # API\n2001:db8::30 shop.example.test # VIP v6\n# comment\n\nbad line\n"
        r = (await c.post(H.format(sid) + "/import", json={"text": paste, "dry_run": True})).json()
        assert [e["hostname"] for e in r["added"]] == ["api.example.test"] and r["unchanged"] == ["shop.example.test"]
        assert len(r["problems"]) == 1 and r["total_after"] == 2
        assert (await c.get("/agent/v1/config")).json()["host_mappings"]["version"] == 2  # dry run: nothing changed
        r = (await c.post(H.format(sid) + "/import", json={"text": paste})).json()
        assert r["version"] == 3
        # replace: only what is pasted remains
        r = (await c.post(H.format(sid) + "/import", json={"text": "10.89.0.40 new.example.test", "mode": "replace"})).json()
        assert sorted(r["removed"]) == ["api.example.test", "shop.example.test"] and r["version"] == 4
        listing = (await c.get(H.format(sid))).json()
        assert [e["hostname"] for e in listing["entries"]] == ["new.example.test"] and listing["version"] == 4

        r = await c.delete(H.format(sid) + f"/{listing['entries'][0]['id']}")
        assert r.status_code == 204
        assert (await c.get("/agent/v1/config")).json()["host_mappings"] == {"version": 5, "entries": []}

        audits = {a.action: a.detail for a in await env.all(select(AuditLog).where(AuditLog.action.like("site.hosts.%")))}
        assert audits["site.hosts.create"]["old"] is None and audits["site.hosts.create"]["new"] == {"ip": "10.89.0.30", "note": "VIP"}
        assert audits["site.hosts.update"]["old"]["ip"] == "10.89.0.30" and audits["site.hosts.update"]["new"]["ip"] == "2001:db8::30"
        assert audits["site.hosts.delete"]["old"]["hostname"] == "new.example.test" and audits["site.hosts.delete"]["new"] is None
        assert {ch["hostname"]: (ch["old"], ch["new"]) for ch in audits["site.hosts.import"]["changes"]} == {
            "new.example.test": (None, {"ip": "10.89.0.40", "note": ""}),
            "api.example.test": ({"ip": "10.89.0.31", "note": "API"}, None),
            "shop.example.test": ({"ip": "2001:db8::30", "note": "VIP v6"}, None)}

        # heartbeat report -> applied flag against the current version
        await c.post("/agent/v1/heartbeat", json={"version": "0.4.0", "stats": {"host_map_version": 4, "host_map_count": 1}})
        rep = (await c.get(H.format(sid))).json()["reported"][0]
        assert rep["host_map_version"] == 4 and rep["applied"] is False
        await c.post("/agent/v1/heartbeat", json={"version": "0.4.0", "stats": {"host_map_version": 5, "host_map_count": 0}})
        site = next(s for s in (await c.get("/api/sites")).json() if s["id"] == sid)
        assert site["host_map_reported"][0]["applied"] is True and site["host_map_count"] == 0

    asyncio.run(body())


def test_max_entries(tmp_path, monkeypatch):
    async def body():
        env = Env(tmp_path, monkeypatch)
        await env.setup(tenant_upload=False, site_upload=None)
        c, sid = env.client, env.site_id
        many = "\n".join(f"10.0.{i // 250}.{i % 250 + 1} h{i}.example.test" for i in range(MAX_ENTRIES))
        r = await c.post(H.format(sid) + "/import", json={"text": many})
        assert r.status_code == 200 and r.json()["total_after"] == MAX_ENTRIES
        assert (await c.post(H.format(sid), json={"hostname": "one-more.example.test", "ip": "10.9.9.9"})).status_code == 400
        r = await c.post(H.format(sid) + "/import", json={"text": "10.9.9.9 one-more.example.test"})
        assert r.status_code == 400 and "at most 500" in r.json()["detail"]

    asyncio.run(body())


def test_viewer_reads_own_tenant_only_and_cannot_write(tmp_path, monkeypatch):
    async def body():
        env = Env(tmp_path, monkeypatch)
        await env.setup(tenant_upload=False, site_upload=None)
        await env.client.post(H.format(env.site_id), json={"hostname": "shop.example.test", "ip": "10.89.0.30"})
        async with dbmod.SessionLocal() as s:
            other = Tenant(name="Acme")
            s.add(other)
            await s.flush()
            hk = Site(tenant_id=other.id, name="HK-DC1")
            viewer = User(email="viewer@globex.example.com", password_hash="x", role="viewer", tenant_id=env.tenant_id)
            s.add_all([hk, viewer])
            await s.commit()
            hk_id, vid = hk.id, viewer.id

        async def _viewer():
            async with dbmod.SessionLocal() as s:
                return await s.get(User, vid)
        env.app.dependency_overrides[current_user] = _viewer
        c = env.client
        r = await c.get(H.format(env.site_id))
        assert r.status_code == 200 and r.json()["entries"][0]["hostname"] == "shop.example.test"
        assert (await c.get(H.format(hk_id))).status_code == 404
        hid = r.json()["entries"][0]["id"]
        assert (await c.post(H.format(env.site_id), json={"hostname": "x.example.test", "ip": "10.0.0.1"})).status_code == 403
        assert (await c.put(H.format(env.site_id) + f"/{hid}", json={"hostname": "x.example.test", "ip": "10.0.0.1"})).status_code == 403
        assert (await c.delete(H.format(env.site_id) + f"/{hid}")).status_code == 403
        assert (await c.post(H.format(env.site_id) + "/import", json={"text": "10.0.0.1 a.example.test"})).status_code == 403

    asyncio.run(body())
