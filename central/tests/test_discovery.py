"""Network discovery on central: settings (community never leaked), config delivery, collector reports
(dedupe by MAC else site+IP, asset matching, suggest / auto-apply), admin actions, viewer scoping, migration."""
import asyncio
import json
import logging

from sqlalchemy import select, text

from app import db as dbmod
from app.migrate import migrate
from app.models import Asset, AuditLog, DiscoveredDevice, Site, SiteDiscovery, Tenant, User
from app.security import current_user

from .test_upload_logs import Env

SECRET = "s3cret-Comm!ty"
S = "/api/sites/{}/discovery"


async def make_env(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    await env.setup(tenant_upload=False, site_upload=None)  # Globex / SG-DC1 (+ agent collector-sg) + admin
    async with dbmod.SessionLocal() as s:
        acme = Tenant(name="Acme Corp")
        s.add(acme)
        await s.flush()
        hk = Site(tenant_id=acme.id, name="HK-DC1")
        s.add(hk)
        await s.flush()
        gv = User(email="viewer@globex.example.com", password_hash="x", role="viewer", tenant_id=env.tenant_id)
        av = User(email="viewer@acme.example.com", password_hash="x", role="viewer", tenant_id=acme.id)
        s.add_all([gv, av])
        await s.commit()
        env.acme_id, env.hk_id, env.gv, env.av = acme.id, hk.id, gv.id, av.id
    return env


def as_user(env, uid):
    async def _u():
        async with dbmod.SessionLocal() as s:
            return await s.get(User, uid)
    env.app.dependency_overrides[current_user] = _u


def report(devices, **kw):
    return {"scan_id": "scan-1", "hosts_scanned": 254, "duration_s": 12.5, "icmp": "dgram", "reason": "schedule",
            "subnets": ["10.89.0.0/24"], "devices": devices, **kw}


DEV_SW = {"ip": "10.89.0.11", "mac": "00:00:0c:aa:bb:01", "vendor": "Cisco Systems, Inc", "hostname": "hk-core-sw1",
          "open_ports": [22, 443], "snmp": {"sys_name": "core-sw1", "sys_descr": "Cisco IOS", "model": "C9300-48P",
                                            "serial": "FOC123", "community": SECRET},
          "guessed_type": "switch", "guess_reason": "SNMP", "alive_via": "icmp"}
DEV_PC = {"ip": "10.89.0.50", "mac": "3C:52:82:00:00:50", "vendor": "HP Inc.", "hostname": "fin-pc-50",
          "open_ports": [445, 3389], "guessed_type": "pc", "alive_via": "icmp"}
DEV_ROUTED = {"ip": "10.50.0.9", "mac": None, "hostname": None, "open_ports": [9100], "guessed_type": "printer",
              "alive_via": "tcp/443"}


def test_settings_validation_and_community_never_leaked(tmp_path, monkeypatch, caplog):
    async def body():
        caplog.set_level(logging.DEBUG)
        env = await make_env(tmp_path, monkeypatch)
        c, sid = env.client, env.site_id
        assert (await c.get(S.format(sid))).json()["enabled"] is False
        for bad in ({"subnets": ["10.0.0.0/21"]}, {"subnets": ["fd00::/64"]}, {"subnets": ["nope"]},
                    {"subnets": ["127.0.0.0/24"]}, {"interval_minutes": 5}, {"ports": [70000]},
                    {"snmp_community": " padded"}):
            assert (await c.put(S.format(sid), json=bad)).status_code == 422, bad
        v0 = (await c.get("/agent/v1/config")).json()["config_version"]
        r = await c.put(S.format(sid), json={"enabled": True, "subnets": ["10.89.0.7/24", "10.90.0.0/22"],
                                             "interval_minutes": 60, "ports": [8080, 22, 8080], "snmp_community": SECRET})
        assert r.status_code == 200
        d = r.json()
        assert d["subnets"] == ["10.89.0.0/24", "10.90.0.0/22"] and d["ports"] == [22, 8080]
        assert d["snmp_community_set"] is True and d["snmp_community_masked"] == "••••••••"
        assert SECRET not in r.text
        cfg = (await c.get("/agent/v1/config")).json()
        assert cfg["config_version"] == v0 + 1
        assert cfg["discovery"] == {"enabled": True, "subnets": ["10.89.0.0/24", "10.90.0.0/22"],
                                    "interval_minutes": 60, "ports": [22, 8080], "snmp_community": SECRET,
                                    "scan_request_id": None}  # only the mTLS collector gets the value
        # omitted / null community keeps it; same value is not a change
        await c.put(S.format(sid), json={"enabled": True, "subnets": ["10.89.0.0/24"], "interval_minutes": 60})
        await c.put(S.format(sid), json={"enabled": True, "subnets": ["10.89.0.0/24"], "interval_minutes": 60,
                                         "snmp_community": SECRET})
        assert (await c.get("/agent/v1/config")).json()["discovery"]["snmp_community"] == SECRET
        # viewer of the tenant: read-only, no masked field, no value
        as_user(env, env.gv)
        r = await c.get(S.format(sid))
        assert r.status_code == 200 and r.json()["snmp_community_set"] is True
        assert "snmp_community_masked" not in r.json() and SECRET not in r.text
        assert (await c.put(S.format(sid), json={"enabled": False})).status_code == 403
        assert (await c.post(S.format(sid) + "/scan")).status_code == 403
        as_user(env, env.av)
        assert (await c.get(S.format(sid))).status_code == 404  # other tenant's site
        as_user(env, env.admin_id)
        # clear
        r = await c.put(S.format(sid), json={"enabled": True, "subnets": ["10.89.0.0/24"], "snmp_community": ""})
        assert r.json()["snmp_community_set"] is False
        assert (await c.get("/agent/v1/config")).json()["discovery"]["snmp_community"] is None
        # the secret is nowhere: audit rows, stored column (encrypted), logs
        audit_text = json.dumps([a.detail for a in await env.all(select(AuditLog))])
        assert SECRET not in audit_text and '"snmp_community": "replaced"' in audit_text and "cleared" in audit_text
        await c.put(S.format(sid), json={"enabled": True, "subnets": ["10.89.0.0/24"], "snmp_community": SECRET})
        stored = await env.scalar(select(SiteDiscovery.snmp_community_enc))
        assert stored and SECRET not in stored
        assert SECRET not in caplog.text

    asyncio.run(body())


def test_scan_now_and_reports_dedupe_match_and_suggest(tmp_path, monkeypatch):
    async def body():
        env = await make_env(tmp_path, monkeypatch)
        c, sid = env.client, env.site_id
        assert (await c.post(S.format(sid) + "/scan")).status_code == 400  # not enabled yet
        await c.put(S.format(sid), json={"enabled": True, "subnets": ["10.89.0.0/24"], "interval_minutes": 0})
        r = (await c.post(S.format(sid) + "/scan")).json()
        assert r["scan_pending"] is True
        req = (await c.get("/agent/v1/config")).json()["discovery"]["scan_request_id"]
        assert req and len(req) == 32
        # existing asset with the switch's MAC but an old IP and no hostname
        a = (await c.post("/api/assets", json={"tenant_id": env.tenant_id, "asset_tag": "GX-SW-1", "name": "Core switch",
                                               "asset_type": "switch", "mac": "00-00-0C-AA-BB-01",
                                               "ip": "10.89.0.200"})).json()
        r = await c.post("/agent/v1/discovery/results", json=report([DEV_SW, DEV_PC, DEV_ROUTED], scan_request_id=req))
        assert r.status_code == 200, r.text
        assert r.json() == {"ok": True, "found": 3, "new": 3, "matched_assets": 1, "applied": 0, "suggested": 1}
        st = (await c.get(S.format(sid))).json()
        assert st["scan_pending"] is False and st["last_scan"]["found"] == 3 and st["last_scan"]["with_mac"] == 2
        lst = (await c.get("/api/discovery")).json()
        assert lst["counts"] == {"pending": 2, "ignored": 0, "added": 1}
        sw = next(i for i in lst["items"] if i["ip"] == "10.89.0.11")
        assert sw["status"] == "added" and sw["asset_tag"] == "GX-SW-1" and sw["mac"] == "00:00:0C:AA:BB:01"
        assert sw["suggestion"] == {"ip": {"old": "10.89.0.200", "new": "10.89.0.11"},
                                    "hostname": {"old": "", "new": "hk-core-sw1"}}
        assert "community" not in json.dumps(sw["snmp"])  # unknown SNMP keys are dropped
        assert (await c.get(f"/api/assets/{a['id']}")).json()["last_seen"] is not None

        # second scan: switch moved IP (same MAC -> same record), routed printer again by site+IP
        r = await c.post("/agent/v1/discovery/results",
                         json=report([{**DEV_SW, "ip": "10.89.0.12"}, DEV_ROUTED, {**DEV_PC, "hostname": "fin-pc-50b"}]))
        assert r.json()["new"] == 0
        assert await env.scalar(text("SELECT count(*) FROM discovered_devices")) == 3
        sw = next(i for i in (await c.get("/api/discovery", params={"q": "00:00:0c"})).json()["items"])
        assert sw["ip"] == "10.89.0.12" and sw["suggestion"]["ip"]["new"] == "10.89.0.12"

        # apply the suggestion -> asset updated, audited as asset.update (source discovery)
        r = await c.post(f"/api/discovery/{sw['id']}/apply")
        assert r.json()["suggestion"] is None
        asset = (await c.get(f"/api/assets/{a['id']}")).json()
        assert asset["ip"] == "10.89.0.12" and asset["hostname"] == "hk-core-sw1"
        upd = [x.detail for x in await env.all(select(AuditLog).where(AuditLog.action == "asset.update"))]
        assert upd[-1]["source"] == "discovery" and upd[-1]["changes"]["ip"] == {"old": "10.89.0.200", "new": "10.89.0.12"}
        sugg = [x for x in await env.all(select(AuditLog).where(AuditLog.action == "discovery.suggest"))]
        assert sugg and sugg[0].user_email == "discovery:collector-sg"

        # auto-update: a later move is applied directly and audited
        await c.put(S.format(sid), json={"enabled": True, "subnets": ["10.89.0.0/24"], "auto_update_assets": True})
        r = await c.post("/agent/v1/discovery/results", json=report([{**DEV_SW, "ip": "10.89.0.13"}]))
        assert r.json()["applied"] == 1
        assert (await c.get(f"/api/assets/{a['id']}")).json()["ip"] == "10.89.0.13"
        last = (await env.all(select(AuditLog).where(AuditLog.action == "asset.update").order_by(AuditLog.id)))[-1]
        assert last.user_email == "discovery:collector-sg" and last.detail["changes"]["ip"]["new"] == "10.89.0.13"

    asyncio.run(body())


def test_admin_actions_bulk_add_link_ignore(tmp_path, monkeypatch):
    async def body():
        env = await make_env(tmp_path, monkeypatch)
        c, sid = env.client, env.site_id
        await c.post("/agent/v1/discovery/results", json=report([DEV_SW, DEV_PC, DEV_ROUTED]))
        items = {i["ip"]: i for i in (await c.get("/api/discovery")).json()["items"]}
        # ignore / restore
        r = (await c.post(f"/api/discovery/{items['10.50.0.9']['id']}/ignore")).json()
        assert r["status"] == "ignored"
        assert (await c.get("/api/discovery", params={"status": "ignored"})).json()["total"] == 1
        # bulk add pending ones; the ignored one is skipped
        ids = [i["id"] for i in items.values()]
        r = (await c.post("/api/discovery/bulk-add", json={"ids": ids, "tag_prefix": "SG-"})).json()
        assert sorted(x["asset_tag"] for x in r["created"]) == ["SG-0001", "SG-0002"]
        assert r["skipped"] == [items["10.50.0.9"]["id"]]
        sw_asset = (await c.get("/api/assets", params={"q": "00:00:0C:AA:BB:01"})).json()["items"][0]
        assert sw_asset["asset_type"] == "switch" and sw_asset["model"] == "C9300-48P" and sw_asset["serial_number"] == "FOC123"
        assert sw_asset["hostname"] == "hk-core-sw1" and sw_asset["brand"] == "Cisco Systems, Inc"
        assert sw_asset["site_name"] == "SG-DC1" and sw_asset["name"] == "hk-core-sw1"
        creates = [x.detail for x in await env.all(select(AuditLog).where(AuditLog.action == "asset.create"))]
        assert all(d["source"] == "discovery" and d["old"] is None for d in creates) and len(creates) == 2
        # restore + link the routed printer to an existing asset; other tenant's asset refused
        await c.post(f"/api/discovery/{items['10.50.0.9']['id']}/restore")
        pr = (await c.post("/api/assets", json={"tenant_id": env.tenant_id, "asset_tag": "PR-1", "name": "Printer",
                                                "ip": "10.50.0.8"})).json()
        other = (await c.post("/api/assets", json={"tenant_id": env.acme_id, "asset_tag": "AC-1", "name": "x"})).json()
        assert (await c.post(f"/api/discovery/{items['10.50.0.9']['id']}/link", json={"asset_id": other["id"]})).status_code == 400
        r = (await c.post(f"/api/discovery/{items['10.50.0.9']['id']}/link", json={"asset_id": pr["id"]})).json()
        assert r["status"] == "added" and r["asset_tag"] == "PR-1"
        assert r["suggestion"] == {"ip": {"old": "10.50.0.8", "new": "10.50.0.9"}}
        links = [x.detail for x in await env.all(select(AuditLog).where(AuditLog.action == "discovery.link"))]
        assert links[0]["old"] == {"status": "pending", "asset_id": None} and links[0]["new"]["asset_id"] == pr["id"]
        # forget one, clear the site
        assert (await c.delete(f"/api/discovery/{items['10.50.0.9']['id']}")).status_code == 204
        assert (await c.request("DELETE", S.format(sid) + "/devices")).json() == {"removed": 2}
        assert (await c.get("/api/assets")).json()["total"] == 4  # assets untouched

    asyncio.run(body())


def test_viewer_scoping_and_read_only(tmp_path, monkeypatch):
    async def body():
        env = await make_env(tmp_path, monkeypatch)
        c = env.client
        await c.post("/agent/v1/discovery/results", json=report([DEV_SW, DEV_PC]))
        rid = (await c.get("/api/discovery")).json()["items"][0]["id"]
        as_user(env, env.gv)
        assert (await c.get("/api/discovery")).json()["total"] == 2
        for path, body_ in ((f"/api/discovery/{rid}/ignore", None), (f"/api/discovery/{rid}/apply", None),
                            (f"/api/discovery/{rid}/link", {"asset_id": 1}), ("/api/discovery/bulk-add", {"ids": [rid]})):
            assert (await c.post(path, json=body_)).status_code == 403, path
        assert (await c.delete(f"/api/discovery/{rid}")).status_code == 403
        as_user(env, env.av)  # other tenant sees nothing
        assert (await c.get("/api/discovery")).json() == {"total": 0, "counts": {"pending": 0, "ignored": 0, "added": 0},
                                                         "items": []}
        assert (await c.get("/api/discovery", params={"tenant_id": env.tenant_id})).json()["total"] == 0

    asyncio.run(body())


def test_migration_adds_discovery_tables_and_asset_last_seen(tmp_path):
    async def body():
        dbmod.configure_engine(f"sqlite+aiosqlite:///{tmp_path}/m.db")
        async with dbmod.engine.begin() as conn:
            await conn.run_sync(dbmod.Base.metadata.create_all)
            await conn.execute(text("INSERT INTO tenants (name, retention_days, upload_logs, created_at) "
                                    "VALUES ('Old Co', 30, 0, '2026-01-01')"))
            await conn.execute(text("INSERT INTO assets (tenant_id, asset_tag, name, asset_type, brand, model, "
                                    "serial_number, ip, mac, hostname, location, assigned_user, supplier, status, "
                                    "notes, created_at, updated_at) VALUES (1, 'OLD-1', 'kept', 'pc', '', '', '', '', "
                                    "'', '', '', '', '', 'in_use', '', '2026-01-01', '2026-01-01')"))
            await conn.execute(text("DROP TABLE discovered_devices"))
            await conn.execute(text("DROP TABLE site_discovery"))
            await conn.execute(text("ALTER TABLE assets DROP COLUMN last_seen"))  # previous release
        async with dbmod.engine.begin() as conn:
            await conn.run_sync(dbmod.Base.metadata.create_all)
            assert await conn.run_sync(migrate) == ["assets.last_seen"]
            assert await conn.run_sync(migrate) == []
        async with dbmod.SessionLocal() as s:
            a = (await s.execute(select(Asset))).scalar_one()
            assert a.name == "kept" and a.last_seen is None
            assert (await s.execute(select(DiscoveredDevice))).first() is None

    asyncio.run(body())
