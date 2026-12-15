"""IT asset register: validation, admin CRUD + audit (old/new), viewer read-only + tenant scoping,
list search / filters / sort / pagination, CSV export + import, Excel export (+ import)."""
import asyncio
import base64
import csv
import io
from datetime import date, timedelta

import pytest
from openpyxl import load_workbook
from sqlalchemy import select, text

from app import db as dbmod
from app.assets import normalize_mac, warranty_state
from app.models import Asset, AuditLog, Device, Site, Tenant, User
from app.security import current_user

from .test_upload_logs import Env

TODAY = date.today()


def d(days: int) -> str:
    return (TODAY + timedelta(days=days)).isoformat()


async def make_env(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    await env.setup(tenant_upload=False, site_upload=None)  # Globex / SG-DC1 / sg-db01-xcc + admin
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
        env.acme_id, env.hk_id, env.globex_viewer, env.acme_viewer = acme.id, hk.id, gv.id, av.id
        env.device_id = (await s.execute(select(Device.id))).scalar_one()
    return env


def as_user(env, uid):
    async def _u():
        async with dbmod.SessionLocal() as s:
            return await s.get(User, uid)
    env.app.dependency_overrides[current_user] = _u


def as_admin(env):
    as_user(env, env.admin_id)


def asset(env, tag, **kw):
    return {"tenant_id": env.tenant_id, "asset_tag": tag, "name": f"Asset {tag}", **kw}


async def seed_assets(env):
    c = env.client
    rows = [
        asset(env, "GX-001", asset_type="server", site_id=env.site_id, device_id=env.device_id, brand="Lenovo",
              model="SR650", ip="10.89.0.22", mac="aa-bb-cc-dd-ee-01", hostname="SG-DB01.globex.test",
              purchase_date="2024-03-01", cost="12999.50", warranty_expiry=d(30), assigned_user="ops",
              supplier="Ingram"),
        asset(env, "GX-002", asset_type="switch", warranty_expiry=d(-5), status="in_use", brand="Cisco"),
        asset(env, "GX-003", asset_type="pc", warranty_expiry=d(400), status="spare", brand="Dell", location="Store"),
        asset(env, "GX-004", asset_type="printer", status="retired", brand="HP"),
        {"tenant_id": env.acme_id, "asset_tag": "AC-001", "name": "Acme firewall", "asset_type": "firewall",
         "site_id": env.hk_id, "warranty_expiry": d(10), "brand": "Fortinet"},
    ]
    ids = {}
    for r in rows:
        resp = await c.post("/api/assets", json=r)
        assert resp.status_code == 201, resp.text
        ids[r["asset_tag"]] = resp.json()["id"]
    return ids


# ------------------------------------------------------------------ units
def test_mac_and_warranty_helpers():
    for v in ("aa:bb:cc:dd:ee:ff", "AA-BB-CC-DD-EE-FF", "aabb.ccdd.eeff", "aabbccddeeff"):
        assert normalize_mac(v) == "AA:BB:CC:DD:EE:FF"
    for bad in ("aa:bb:cc:dd:ee", "gg:bb:cc:dd:ee:ff", "aa:bb-cc:dd:ee:ff:00", "aa:bb:cc:dd:ee:ff:00"):
        with pytest.raises(ValueError):
            normalize_mac(bad)
    ref = date(2026, 6, 1)
    assert warranty_state(None, ref) == "none"
    assert warranty_state(date(2026, 5, 31), ref) == "expired"
    assert warranty_state(date(2026, 6, 1), ref) == "expiring"
    assert warranty_state(date(2026, 8, 30), ref) == "expiring"   # 90 days
    assert warranty_state(date(2026, 8, 31), ref) == "ok"


def test_migration_adds_assets_table_without_touching_data(tmp_path):
    async def body():
        dbmod.configure_engine(f"sqlite+aiosqlite:///{tmp_path}/m.db")
        async with dbmod.engine.begin() as conn:
            await conn.run_sync(dbmod.Base.metadata.create_all)
            await conn.execute(text("INSERT INTO tenants (name, retention_days, upload_logs, created_at) "
                                    "VALUES ('Old Co', 30, 0, '2026-01-01')"))
            await conn.execute(text("DROP TABLE assets"))  # previous release
        async with dbmod.engine.begin() as conn:  # what init_db does on start
            await conn.run_sync(dbmod.Base.metadata.create_all)
        async with dbmod.SessionLocal() as s:
            assert (await s.execute(select(Tenant.name))).scalar_one() == "Old Co"
            assert (await s.execute(select(Asset))).first() is None

    asyncio.run(body())


# ------------------------------------------------------------------ CRUD, validation, audit
def test_admin_crud_validation_and_audit(tmp_path, monkeypatch):
    async def body():
        env = await make_env(tmp_path, monkeypatch)
        c = env.client
        ids = await seed_assets(env)
        a = (await c.get(f"/api/assets/{ids['GX-001']}")).json()
        assert a["mac"] == "AA:BB:CC:DD:EE:01" and a["hostname"] == "sg-db01.globex.test"
        assert a["site_name"] == "SG-DC1" and a["device_name"] == "sg-db01-xcc" and a["tenant_name"] == "Globex"
        assert a["cost"] == 12999.5 and a["warranty_state"] == "expiring" and a["warranty_days_left"] == 30
        assert a["type_label"] == "Server" and a["status_label"] == "In use"

        bad = [({"ip": "10.0.0.300"}, 422), ({"mac": "zz:zz"}, 422), ({"asset_type": "toaster"}, 422),
               ({"status": "lost"}, 422), ({"hostname": "bad_host"}, 422), ({"cost": "-1"}, 422),
               ({"purchase_date": "2024-13-01"}, 422), ({"name": "  "}, 422),
               ({"site_id": env.hk_id}, 400),        # site of another tenant
               ({"device_id": 999}, 400)]
        for extra, code in bad:
            r = await c.post("/api/assets", json=asset(env, "GX-BAD", **extra))
            assert r.status_code == code, (extra, r.text)
        assert (await c.post("/api/assets", json=asset(env, "gx-001"))).status_code == 409  # unique per tenant
        # same tag in another tenant is fine
        r = await c.post("/api/assets", json={"tenant_id": env.acme_id, "asset_tag": "GX-001", "name": "Acme copy"})
        assert r.status_code == 201

        upd = {**asset(env, "GX-001"), "name": "DB server", "status": "repair", "warranty_expiry": d(200),
               "site_id": env.site_id, "device_id": env.device_id, "asset_type": "server"}
        r = await c.put(f"/api/assets/{ids['GX-001']}", json=upd)
        assert r.json()["status"] == "repair" and r.json()["ip"] == ""
        assert (await c.put(f"/api/assets/{ids['GX-001']}", json={**upd, "tenant_id": env.acme_id})).status_code == 400
        assert (await c.delete(f"/api/assets/{ids['GX-004']}")).status_code == 204
        assert (await c.get(f"/api/assets/{ids['GX-004']}")).status_code == 404

        logs = {}
        for x in await env.all(select(AuditLog).where(AuditLog.action.like("asset.%")).order_by(AuditLog.id)):
            logs.setdefault(x.action, []).append(x.detail)
        assert logs["asset.create"][0]["old"] is None and logs["asset.create"][0]["new"]["mac"] == "AA:BB:CC:DD:EE:01"
        ch = logs["asset.update"][0]["changes"]
        assert ch["name"] == {"old": "Asset GX-001", "new": "DB server"}
        assert ch["status"] == {"old": "in_use", "new": "repair"} and ch["ip"] == {"old": "10.89.0.22", "new": ""}
        assert ch["cost"] == {"old": 12999.5, "new": None} and "asset_tag" not in ch
        assert logs["asset.delete"][0]["old"]["asset_tag"] == "GX-004" and logs["asset.delete"][0]["new"] is None

    asyncio.run(body())


def test_list_search_filters_sort_pagination(tmp_path, monkeypatch):
    async def body():
        env = await make_env(tmp_path, monkeypatch)
        c = env.client
        await seed_assets(env)

        async def tags(**params):
            r = (await c.get("/api/assets", params=params)).json()
            return r["total"], [i["asset_tag"] for i in r["items"]]

        assert await tags() == (5, ["AC-001", "GX-001", "GX-002", "GX-003", "GX-004"])
        assert await tags(tenant_id=env.tenant_id, limit=2, offset=2) == (4, ["GX-003", "GX-004"])
        assert await tags(site_id=env.site_id) == (1, ["GX-001"])
        assert await tags(type="switch,pc") == (2, ["GX-002", "GX-003"])
        assert await tags(status="retired") == (1, ["GX-004"])
        assert await tags(warranty="expired") == (1, ["GX-002"])
        assert await tags(warranty="expiring") == (2, ["AC-001", "GX-001"])
        assert await tags(warranty="ok") == (1, ["GX-003"])
        assert await tags(warranty="none") == (1, ["GX-004"])
        assert await tags(q="aa:bb:cc") == (1, ["GX-001"])
        assert await tags(q="dell store") == (1, ["GX-003"])
        assert await tags(sort="warranty_expiry", order="desc") == (5, ["GX-003", "GX-001", "AC-001", "GX-002", "GX-004"])
        assert (await tags(sort="brand"))[1][0] == "GX-002"  # Cisco
        assert (await c.get("/api/assets", params={"sort": "password"})).status_code == 422
        assert (await c.get("/api/assets", params={"warranty": "soon"})).status_code == 422

    asyncio.run(body())


def test_viewer_read_only_and_tenant_scoped(tmp_path, monkeypatch):
    async def body():
        env = await make_env(tmp_path, monkeypatch)
        c = env.client
        ids = await seed_assets(env)
        as_user(env, env.globex_viewer)
        r = (await c.get("/api/assets")).json()
        assert r["total"] == 4 and all(i["tenant_name"] == "Globex" for i in r["items"])
        assert (await c.get("/api/assets", params={"tenant_id": env.acme_id})).json()["total"] == 0
        assert (await c.get(f"/api/assets/{ids['AC-001']}")).status_code == 404
        assert (await c.get(f"/api/assets/{ids['GX-001']}")).status_code == 200
        assert (await c.post("/api/assets", json=asset(env, "GX-900"))).status_code == 403
        assert (await c.put(f"/api/assets/{ids['GX-001']}", json=asset(env, "GX-001"))).status_code == 403
        assert (await c.delete(f"/api/assets/{ids['GX-001']}")).status_code == 403
        assert (await c.post("/api/assets/import", json={"content": "Asset tag,Name\nX,Y"})).status_code == 403
        csv_text = (await c.get("/api/assets/export.csv")).text
        assert "GX-001" in csv_text and "AC-001" not in csv_text
        as_user(env, env.acme_viewer)
        assert [i["asset_tag"] for i in (await c.get("/api/assets")).json()["items"]] == ["AC-001"]

    asyncio.run(body())


# ------------------------------------------------------------------ CSV
def test_csv_export_and_import(tmp_path, monkeypatch):
    async def body():
        env = await make_env(tmp_path, monkeypatch)
        c = env.client
        await seed_assets(env)
        r = await c.get("/api/assets/export.csv", params={"tenant_id": env.tenant_id, "status": "in_use"})
        assert r.headers["content-type"].startswith("text/csv")
        assert "attachment" in r.headers["content-disposition"]
        rows = list(csv.DictReader(io.StringIO(r.text.lstrip("﻿"))))
        assert [x["Asset tag"] for x in rows] == ["GX-001", "GX-002"]
        assert rows[0]["Purchase date"] == "2024-03-01" and rows[0]["Cost"] == "12999.5"
        assert rows[0]["Type"] == "Server" and rows[0]["Site"] == "SG-DC1" and rows[0]["Linked device"] == "sg-db01-xcc"

        # round trip: change one row, add one new; Tenant column decides the tenant
        rows[1]["Status"] = "Repair"
        rows.append({**{k: "" for k in rows[0]}, "Asset tag": "GX-100", "Name": "New AP", "Type": "Access point",
                     "Tenant": "Globex", "Warranty expiry": "31/12/2030", "MAC address": "0011.2233.4455"})
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
        preview = (await c.post("/api/assets/import", json={"content": buf.getvalue(), "dry_run": True})).json()
        assert preview["created"] == ["GX-100"] and preview["updated"] == ["GX-002"]
        assert preview["unchanged"] == ["GX-001"] and preview["imported"] is False
        assert (await c.get("/api/assets", params={"q": "GX-100"})).json()["total"] == 0
        res = (await c.post("/api/assets/import", json={"content": buf.getvalue()})).json()
        assert res["imported"] is True
        new = (await c.get("/api/assets", params={"q": "GX-100"})).json()["items"][0]
        assert new["asset_type"] == "ap" and new["warranty_expiry"] == "2030-12-31" and new["mac"] == "00:11:22:33:44:55"
        gx2 = (await c.get("/api/assets", params={"q": "GX-002"})).json()["items"][0]
        assert gx2["status"] == "repair" and gx2["brand"] == "Cisco"
        audit = (await env.all(select(AuditLog).where(AuditLog.action == "asset.import")))[0].detail
        assert audit["created"] == 1 and audit["updated"] == 1
        assert {i["asset_tag"] for i in audit["items"]} == {"GX-100", "GX-002"}
        assert [i for i in audit["items"] if i["asset_tag"] == "GX-002"][0]["changes"]["status"] == {
            "old": "in_use", "new": "repair"}

        # any invalid row -> nothing imported; minimal columns + default tenant
        bad = "Asset tag,Name,IP address,Type,Site\nGX-200,ok,10.0.0.1,Server,\nGX-201,bad ip,10.0.0.999,Server,\n" \
              "GX-202,bad type,,Toaster,\nGX-203,bad site,,Other,HK-DC1\nGX-200,dup,,,\n"
        r = await c.post("/api/assets/import", json={"content": bad, "tenant_id": env.tenant_id})
        assert r.status_code == 400 and r.json()["imported"] is False
        assert [e["row"] for e in r.json()["errors"]] == [3, 4, 5, 6]
        assert (await c.get("/api/assets", params={"q": "GX-200"})).json()["total"] == 0
        r = await c.post("/api/assets/import", json={"content": "Asset tag,Name\nX-1,No tenant"})
        assert r.status_code == 400 and "no default tenant" in r.json()["errors"][0]["error"]
        assert (await c.post("/api/assets/import", json={"content": "Foo,Bar\n1,2"})).status_code == 400

    asyncio.run(body())


# ------------------------------------------------------------------ Excel
def test_xlsx_export_format_filters_and_scoping(tmp_path, monkeypatch):
    async def body():
        env = await make_env(tmp_path, monkeypatch)
        c = env.client
        await seed_assets(env)

        async def workbook(**params):
            r = await c.get("/api/assets/export.xlsx", params=params)
            assert r.status_code == 200
            assert r.headers["content-type"] == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            assert r.headers["content-disposition"].endswith('.xlsx"')
            return load_workbook(io.BytesIO(r.content)).active

        ws = await workbook()
        headers = [cell.value for cell in ws[1]]
        assert headers[:6] == ["Asset tag", "Name", "Type", "Status", "Tenant", "Site"]
        assert "Purchase date" in headers and "Warranty expiry" in headers and "Cost" in headers
        assert all(cell.font.bold for cell in ws[1])
        assert ws.freeze_panes == "A2"
        assert [r[0].value for r in ws.iter_rows(min_row=2)] == ["AC-001", "GX-001", "GX-002", "GX-003", "GX-004"]
        col = {h: i + 1 for i, h in enumerate(headers)}
        pd = ws.cell(row=3, column=col["Purchase date"])  # GX-001
        assert pd.is_date and pd.value.date() == date(2024, 3, 1) and pd.number_format == "yyyy-mm-dd"
        we = ws.cell(row=3, column=col["Warranty expiry"])
        assert we.is_date and we.value.date() == TODAY + timedelta(days=30) and we.number_format == "yyyy-mm-dd"
        cost = ws.cell(row=3, column=col["Cost"])
        assert cost.value == 12999.5 and cost.number_format == "#,##0.00"
        assert ws.cell(row=5, column=col["Purchase date"]).value is None  # GX-003: no date -> empty cell
        from openpyxl.utils import get_column_letter
        widths = {h: ws.column_dimensions[get_column_letter(i)].width for h, i in col.items()}
        assert widths["Purchase date"] >= 12 and widths["Asset tag"] >= len("Asset tag")
        assert widths["Hostname"] >= len("sg-db01.globex.test")  # fitted to the longest value
        assert widths["Name"] < widths["Hostname"] + 10

        ws = await workbook(warranty="expiring", sort="asset_tag", order="desc")  # filters respected
        assert [r[0].value for r in ws.iter_rows(min_row=2)] == ["GX-001", "AC-001"]
        as_user(env, env.globex_viewer)                                            # tenant scoping
        ws = await workbook()
        assert {r[4].value for r in ws.iter_rows(min_row=2)} == {"Globex"}
        assert len(list(ws.iter_rows(min_row=2))) == 4

        # xlsx import round trip (admin): edit a cell, re-import
        as_admin(env)
        r = await c.get("/api/assets/export.xlsx", params={"q": "GX-003"})
        wb = load_workbook(io.BytesIO(r.content))
        wb.active.cell(row=2, column=col["Location"]).value = "Server room"
        out = io.BytesIO()
        wb.save(out)
        res = (await c.post("/api/assets/import", json={"format": "xlsx",
                                                        "content": base64.b64encode(out.getvalue()).decode()})).json()
        assert res["imported"] is True and res["updated"] == ["GX-003"]
        assert (await c.get("/api/assets", params={"q": "GX-003"})).json()["items"][0]["location"] == "Server room"
        assert (await c.post("/api/assets/import", json={"format": "xlsx", "content": "bm90IGEgemlw"})).status_code == 400

    asyncio.run(body())
