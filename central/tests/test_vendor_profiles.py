"""Vendor profiles on central: normalised component faults, SNMP + Redfish merge, component alerts (baseline on
first poll, cooldown, recovery), device vendor 'auto', SNMPv3 protocols end to end (keys never returned or
audited), migration of an existing database."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, text

from app import components
from app import db as dbmod
from app.migrate import migrate
from app.models import AlertEvent, AlertRule, AuditLog, Device

from .test_upload_logs import Env

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def idrac(psu2="OK", disk="OK", vd="OK", **extra):
    return {"health": "OK" if psu2 == disk == "OK" else "Critical", "power_state": "On", "profile": "dell_idrac",
            "psus": [{"name": "PS1 Status", "health": "OK"}, {"name": "PS2 Status", "health": psu2}],
            "disks": [{"name": "Physical Disk 0:1:0", "health": "OK"},
                      {"name": "Physical Disk 0:1:1", "health": disk, "state": "failed" if disk != "OK" else "online"}],
            "volumes": [{"name": "Virtual Disk 0", "health": vd, "raid": "RAID 1"}],
            "fans": [{"name": "Fan1", "health": "OK", "rpm": 7000}], **extra}


# ------------------------------------------------------------------ pure functions
def test_faults_cover_all_sections_and_ignore_ok_unknown():
    present, f = components.faults({
        **idrac(psu2="Critical"), "temperatures": [{"name": "Inlet", "health": "Warning", "c": 41}],
        "dimms": [{"name": "A1", "health": "Unknown"}], "memory_health": "Warning",
        "supplies": [{"name": "Black Toner", "health": "Warning", "level_pct": 4}],
        "ups": {"health": "Warning", "on_battery": True}, "sensors": "garbage", "cpus": [None, 3],
    })
    assert {"psus", "disks", "volumes", "fans", "temperatures", "dimms", "memory_health", "supplies", "ups",
            "cpus"} <= present
    assert set(f) == {"psus:PS2 Status", "temperatures:Inlet", "memory_health:Memory", "supplies:Black Toner",
                      "ups:UPS"}
    assert components.describe(f["supplies:Black Toner"]) == "Black Toner Warning (4%)"
    assert components.describe(f["temperatures:Inlet"]) == "Inlet Warning"
    assert components.describe(f["ups:UPS"]) == "UPS Warning (on battery)"
    assert f["psus:PS2 Status"]["label"] == "PS2 Status"  # no "PSU PS2 Status"


def test_diff_baseline_then_new_escalated_recovered_and_missing_section_kept():
    st, new, rec, base = components.diff(None, "snmp", idrac(psu2="Critical"), NOW)
    assert base and new == {} and rec == {} and "psus:PS2 Status" in st["snmp"]["faults"]
    st, new, rec, base = components.diff(st, "snmp", idrac(psu2="Critical", vd="Warning"), NOW + timedelta(minutes=1))
    assert not base and set(new) == {"volumes:Virtual Disk 0"} and rec == {}
    assert st["snmp"]["faults"]["psus:PS2 Status"]["since"] == NOW.isoformat()  # unchanged fault keeps its start
    st, new, _, _ = components.diff(st, "snmp", idrac(psu2="Critical", vd="Critical"), NOW)
    assert set(new) == {"volumes:Virtual Disk 0"}  # Warning -> Critical escalates
    no_psu = {k: v for k, v in idrac(vd="Critical").items() if k != "psus"}  # PSU table timed out
    st, new, rec, _ = components.diff(st, "snmp", no_psu, NOW)
    assert new == {} and rec == {} and "psus:PS2 Status" in st["snmp"]["faults"]
    st, new, rec, _ = components.diff(st, "snmp", idrac(), NOW)
    assert set(rec) == {"psus:PS2 Status", "volumes:Virtual Disk 0"} and st["snmp"]["faults"] == {}
    # Redfish names the same PSU differently: its own state, no cross-source flapping
    st, new, rec, base = components.diff(st, "redfish", {"psus": [{"name": "PSU 2", "health": "Critical"}]}, NOW)
    assert base and st["snmp"]["faults"] == {} and "psus:PSU 2" in st["redfish"]["faults"]


def test_merge_metrics_keeps_both_sources_and_drops_stale_keys():
    m = components.merge_metrics({"cpu_pct": 5, "source": "snmp", "ts": NOW.isoformat()}, "redfish",
                                 {"bios_version": "2.1", "psus": [1]}, NOW)  # legacy row (no _owners)
    assert m["cpu_pct"] == 5 and m["bios_version"] == "2.1" and m["source"] == "redfish"
    m = components.merge_metrics(m, "snmp", {"cpu_pct": 9, "psus": [2]}, NOW + timedelta(seconds=30))
    assert (m["cpu_pct"], m["psus"], m["bios_version"]) == (9, [2], "2.1")
    m = components.merge_metrics(m, "snmp", {"cpu_pct": 7}, NOW + timedelta(seconds=60))
    assert "psus" not in m  # snmp owned it last and no longer reports it
    m = components.merge_metrics(m, "snmp", {"cpu_pct": 6}, NOW + timedelta(minutes=20))
    assert "bios_version" not in m and set(m["sources"]) == {"snmp"}  # redfish stopped > 15 min ago


def test_merge_prefers_snmp_for_keys_both_sources_report():
    snmp_disks = [{"name": "Physical Disk 0:1:2", "health": "Critical"}]
    m = components.merge_metrics({}, "snmp", {"disks": snmp_disks, "health": "Critical"}, NOW)
    m = components.merge_metrics(m, "redfish", {"disks": [{"name": "Disk 2", "health": "OK"}], "health": "OK",
                                                "bios_version": "2.1"}, NOW + timedelta(seconds=10))
    assert m["disks"] == snmp_disks and m["health"] == "Critical" and m["bios_version"] == "2.1"
    m = components.merge_metrics(m, "snmp", {"health": "OK"}, NOW + timedelta(seconds=40))  # SNMP lost the table
    assert "disks" not in m  # Redfish fills it again on its next poll
    m = components.merge_metrics(m, "redfish", {"disks": [{"name": "Disk 2", "health": "OK"}]}, NOW + timedelta(seconds=50))
    assert m["disks"][0]["name"] == "Disk 2"


# ------------------------------------------------------------------ ingest + alerts
async def make_env(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    await env.setup(tenant_upload=True, site_upload=None)
    async with dbmod.SessionLocal() as s:
        rule = AlertRule(name="Hardware component failure", rule_type="component_health", severity="critical",
                         cooldown_seconds=3600)
        s.add(rule)
        await s.commit()
    env.device_id = await env.scalar(select(Device.id))
    return env


def metric(env, data, source="snmp", ts=None, reachable=True):
    return {"device_id": env.device_id, "ts": (ts or datetime.now(timezone.utc)).isoformat(), "source": source,
            "reachable": reachable, "error": None if reachable else "timeout", "data": data}


async def post(env, *metrics):
    r = await env.client.post("/agent/v1/ingest", json={"logs": [], "metrics": list(metrics), "url_checks": []})
    assert r.status_code == 200, r.text


def test_component_alerts_baseline_cooldown_recovery(tmp_path, monkeypatch):
    async def body():
        env = await make_env(tmp_path, monkeypatch)
        alerts = lambda: env.all(select(AlertEvent).order_by(AlertEvent.id))  # noqa: E731
        await post(env, metric(env, idrac(psu2="Critical")))  # first poll: existing fault is the baseline
        dev = (await env.all(select(Device)))[0]
        assert dev.status == "degraded" and "PS2 Status Critical" in dev.status_reason and await alerts() == []
        await post(env, metric(env, idrac(psu2="Critical", disk="Critical", vd="Warning")))
        ev = await alerts()
        assert len(ev) == 1 and ev[0].severity == "critical" and ev[0].device_id == env.device_id
        assert ev[0].title == "Hardware FAULT: sg-db01-xcc - Physical Disk 0:1:1 Critical (failed) (+1 more)"
        reported = ev[0].message.split("\n\n")[0]
        assert "- Virtual Disk 0 Warning" in reported and "PS2" not in reported
        await post(env, metric(env, idrac(psu2="Critical", disk="Critical", vd="Warning")))  # unchanged
        await post(env, metric(env, {}, reachable=False))  # unreachable: no component evaluation
        assert len(await alerts()) == 1
        await post(env, metric(env, idrac(psu2="Critical")))  # disk replaced, rebuilt
        ev = await alerts()
        assert len(ev) == 2 and ev[1].severity == "info"
        assert ev[1].title == "Hardware RECOVERED: sg-db01-xcc - Physical Disk 0:1:1, Virtual Disk 0"
        await post(env, metric(env, idrac(psu2="Critical", disk="Critical")))  # flaps within the cooldown
        await post(env, metric(env, idrac(psu2="Critical")))
        assert len(await alerts()) == 2  # no storm: suppressed fault, silent recovery
        await post(env, metric(env, idrac()))  # baseline PSU fault cleared: never alerted -> no recovery mail
        assert len(await alerts()) == 2
        dev = (await env.all(select(Device)))[0]
        assert dev.status == "up" and dev.component_state["snmp"]["faults"] == {}
        r = (await env.client.get(f"/api/devices/{env.device_id}")).json()
        assert r["component_faults"] == [] and "_owners" not in r["metrics"]

    asyncio.run(body())


def test_warning_only_fault_uses_warning_severity_and_device_api_lists_faults(tmp_path, monkeypatch):
    async def body():
        env = await make_env(tmp_path, monkeypatch)
        ups = {"ups": {"health": "OK", "on_battery": False, "battery_pct": 100}, "profile": "apc"}
        await post(env, metric(env, ups))
        await post(env, metric(env, {**ups, "ups": {"health": "Warning", "on_battery": True, "battery_pct": 93}}))
        ev = await env.all(select(AlertEvent))
        assert len(ev) == 1 and ev[0].severity == "warning" and ev[0].title.endswith("UPS Warning (on battery)")
        r = (await env.client.get(f"/api/devices/{env.device_id}")).json()
        assert r["status"] == "degraded" and r["component_faults"][0]["label"] == "UPS"
        assert r["metrics"]["ups"]["battery_pct"] == 93

    asyncio.run(body())


def test_snmp_and_redfish_merge_without_flapping(tmp_path, monkeypatch):
    async def body():
        env = await make_env(tmp_path, monkeypatch)
        rf = {"bios_version": "2.19.1", "service_tag": "7XYZ123", "psus": [{"name": "PSU 2", "health": "OK"}],
              "health": "OK"}
        await post(env, metric(env, idrac(), "snmp"), metric(env, rf, "redfish"))
        await post(env, metric(env, idrac(psu2="Critical"), "snmp"))
        d = (await env.client.get(f"/api/devices/{env.device_id}")).json()
        assert d["metrics"]["bios_version"] == "2.19.1" and d["metrics"]["profile"] == "dell_idrac"
        assert d["status"] == "degraded"
        await post(env, metric(env, rf, "redfish"))  # Redfish still says OK for its own PSU name
        d = (await env.client.get(f"/api/devices/{env.device_id}")).json()
        assert len(await env.all(select(AlertEvent))) == 1  # one alert, from the SNMP source
        assert d["component_faults"][0]["source"] == "snmp"
        assert d["status"] == "degraded" and d["metrics"]["psus"][1]["name"] == "PS2 Status"  # no flapping
        # a fault only Redfish sees (drive) degrades the device although SNMP data is clean
        await post(env, metric(env, idrac(), "snmp"))
        await post(env, metric(env, {**rf, "disks": [{"name": "Disk 9", "health": "Critical"}]}, "redfish"))
        await post(env, metric(env, idrac(), "snmp"))
        d = (await env.client.get(f"/api/devices/{env.device_id}")).json()
        assert d["status"] == "degraded" and "Disk 9 Critical" in d["status_reason"]
        both = {"psus": [{"name": "PS2 Status", "health": "Critical"}]}
        await post(env, metric(env, {**rf, **both}, "redfish"), metric(env, idrac(psu2="Critical"), "snmp"))
        rows = [f for f in (await env.client.get(f"/api/devices/{env.device_id}")).json()["component_faults"]
                if f["key"] == "psus:PS2 Status"]
        assert len(rows) == 1 and rows[0]["source"] == "redfish + snmp"  # one row per component

    asyncio.run(body())


# ------------------------------------------------------------------ device API: vendor auto, SNMPv3
V3 = {"username": "netwatch-ro", "auth_protocol": "SHA256", "auth_key": "Auth-Key-123!", "priv_protocol": "AES",
      "priv_key": "Priv-Key-456!"}


def test_vendor_auto_default_and_snmpv3_end_to_end(tmp_path, monkeypatch):
    async def body():
        env = await make_env(tmp_path, monkeypatch)
        c, sid = env.client, env.site_id
        base = {"site_id": sid, "name": "dell-r440-idrac", "ip": "10.20.0.40", "poll_snmp": True}
        r = await c.post("/api/devices", json=base | {"snmp_community": "public"})
        assert r.status_code == 201 and r.json()["vendor"] == "auto"
        assert (await c.post("/api/devices", json=base | {"ip": "10.20.0.41", "vendor": "acme"})).status_code == 422
        for bad in ({**V3, "auth_key": "short"}, {**V3, "auth_protocol": "SHA512"}, {**V3, "priv_protocol": "3DES"}):
            r = await c.post("/api/devices", json=base | {"ip": "10.20.0.42", "snmp_version": "3", "snmp_v3": bad})
            assert r.status_code == 422, bad
        r = await c.post("/api/devices", json=base | {"ip": "10.20.0.43", "vendor": "dell", "snmp_version": "3",
                                                       "snmp_v3": V3})
        assert r.status_code == 201
        d = r.json()
        assert (d["snmp_v3_username"], d["snmp_v3_auth_protocol"], d["snmp_v3_priv_protocol"]) == \
            ("netwatch-ro", "SHA256", "AES")
        assert d["snmp_v3_auth_key_set"] and d["snmp_v3_priv_key_set"]
        listing = (await c.get("/api/devices")).text + (await c.get(f"/api/devices/{d['id']}")).text
        assert V3["auth_key"] not in listing and V3["priv_key"] not in listing
        cfg = (await c.get("/agent/v1/config")).json()
        item = next(x for x in cfg["devices"] if x["id"] == d["id"])
        assert item["vendor"] == "dell" and item["snmp"]["v3"] == {
            "username": "netwatch-ro", "auth_protocol": "SHA256", "priv_protocol": "AES",
            "auth_key": V3["auth_key"], "priv_key": V3["priv_key"]}  # only the mTLS collector gets the keys
        # edit without keys keeps them; switching to authNoPriv drops the stored priv key
        upd = base | {"ip": "10.20.0.43", "vendor": "dell", "snmp_version": "3",
                      "snmp_v3": {"username": "netwatch-ro", "auth_protocol": "MD5", "priv_protocol": "NONE"}}
        d = (await c.put(f"/api/devices/{d['id']}", json=upd)).json()
        assert d["snmp_v3_auth_protocol"] == "MD5" and d["snmp_v3_auth_key_set"] and not d["snmp_v3_priv_key_set"]
        item = next(x for x in (await c.get("/agent/v1/config")).json()["devices"] if x["id"] == d["id"])
        assert item["snmp"]["v3"]["auth_key"] == V3["auth_key"] and item["snmp"]["v3"]["priv_key"] is None
        # authPriv without any auth key is rejected
        r = await c.post("/api/devices", json=base | {"ip": "10.20.0.44", "snmp_version": "3",
                                                       "snmp_v3": {"username": "u", "priv_key": "Priv-Key-456!"}})
        assert r.status_code == 400
        audit = json.dumps([a.detail for a in await env.all(select(AuditLog))])
        assert V3["auth_key"] not in audit and V3["priv_key"] not in audit and '"public"' not in audit
        assert '"auth_key": "replaced"' in audit and '"auth_protocol": "SHA256"' in audit
        # existing devices keep their stored vendor (no migration of the value)
        assert (await c.get(f"/api/devices/{env.device_id}")).json()["vendor"] == "lenovo"

    asyncio.run(body())


def test_migration_adds_component_state_and_default_rule_once(tmp_path):
    async def body():
        dbmod.configure_engine(f"sqlite+aiosqlite:///{tmp_path}/m.db")
        async with dbmod.engine.begin() as conn:
            await conn.run_sync(dbmod.Base.metadata.create_all)
            await conn.execute(text("INSERT INTO tenants (name, retention_days, upload_logs, created_at) "
                                    "VALUES ('Old Co', 30, 0, '2026-01-01')"))
            await conn.execute(text("INSERT INTO sites (tenant_id, name, location, config_version, created_at) "
                                    "VALUES (1, 'OLD-DC', 'HK', 7, '2026-01-01')"))
            await conn.execute(text(
                "INSERT INTO devices (site_id, name, ip, vendor, device_type, model, poll_snmp, snmp_version, "
                "snmp_port, poll_redfish, redfish_verify_tls, status, status_reason, metrics, created_at) VALUES "
                "(1, 'old-sw', '10.0.0.1', 'cisco', 'switch', '', 1, '2c', 161, 0, 0, 'up', '', "
                "'{\"cpu_pct\": 5, \"source\": \"snmp\"}', '2026-01-01')"))
            await conn.execute(text("ALTER TABLE devices DROP COLUMN component_state"))  # previous release
        async with dbmod.engine.begin() as conn:
            await conn.run_sync(dbmod.Base.metadata.create_all)
            assert await conn.run_sync(migrate) == ["devices.component_state"]
            assert await conn.run_sync(migrate) == []
        async with dbmod.SessionLocal() as s:
            dev = (await s.execute(select(Device))).scalar_one()
            assert (dev.vendor, dev.metrics["cpu_pct"], dev.component_state) == ("cisco", 5, None)
            rules = (await s.execute(select(AlertRule))).scalars().all()
            assert [(r.name, r.rule_type, r.severity, r.cooldown_seconds, r.enabled, r.tenant_id) for r in rules] == \
                [("Hardware component failure", "component_health", "critical", 3600, True, None)]

    asyncio.run(body())
