"""Remote on-demand search of a local-only collector's logs: UI -> central (memory) <- collector long-poll.
Nothing found is written to ClickHouse or Postgres; only an audit row (no log text)."""
import asyncio
import json

from sqlalchemy import select, text

from app import clickhouse
from app.config import get_settings
from app.models import Agent, AuditLog, Site, Tenant, User
from app.remote_logs import Broker, broker
from app.security import current_user

from .test_upload_logs import Env

ROWS = [{"ts": "2026-12-12T10:00:0%d+00:00" % i, "source_ip": "10.89.0.22", "hostname": "sg-db01-xcc",
         "app_name": "XCC", "severity": 2, "message": f"PSU failure: secret line {i}"} for i in range(3)]


async def make_env(tmp_path, monkeypatch, timeout=3.0):
    broker.__init__()  # fresh in-memory broker per event loop
    monkeypatch.setattr(get_settings(), "local_log_query_timeout", timeout)
    env = Env(tmp_path, monkeypatch)
    await env.setup(tenant_upload=False, site_upload=None)
    return env


async def fake_collector(env, rows=ROWS, **extra):
    """What collector/collector/remote_query.py does: long-poll, search, post the result."""
    r = await env.client.get("/agent/v1/log-queries", params={"wait": 5})
    queries = r.json()["queries"]
    for q in queries:
        res = await env.client.post(f"/agent/v1/log-queries/{q['id']}/result",
                                    json={"rows": rows, "total": len(rows), "truncated": False, "store_rows": 99,
                                          **extra})
        assert res.status_code == 200
    return queries


def test_broker_delivers_once_per_agent_and_expires():
    async def body():
        b = Broker(ttl=0.2)
        waiter = asyncio.create_task(b.wait_for_agent(1, 7, 2))
        await asyncio.sleep(0.05)
        q = b.create(1, {"q": "x"}, {7: "c1", 8: "c2"})
        got = await waiter
        assert [g["id"] for g in got] == [q.id] and got[0]["q"] == "x"
        assert await b.wait_for_agent(1, 7, 0.05) == []          # already delivered to agent 7
        assert await b.wait_for_agent(2, 8, 0.05) == []          # other site
        assert not b.submit(q.id, 99, {"rows": []})              # not an expected agent
        assert b.submit(q.id, 7, {"rows": []}) and not q.done.is_set()
        assert b.submit(q.id, 8, {"rows": []}) and q.done.is_set()
        await asyncio.sleep(0.25)
        b.expire()
        assert b.queries == {} and b.polling(7) and not b.polling(5)

    asyncio.run(body())


def test_ui_query_round_trip_is_not_stored(tmp_path, monkeypatch):
    async def body():
        env = await make_env(tmp_path, monkeypatch)
        collector = asyncio.create_task(fake_collector(env))
        await asyncio.sleep(0.05)
        r = await env.client.post(f"/api/sites/{env.site_id}/local-logs/query",
                                  json={"q": "psu failure", "ip": "10.89.0.0/24", "since_minutes": 60,
                                        "max_severity": 3, "limit": 2})
        assert r.status_code == 200, r.text
        d = r.json()
        queries = await collector
        # the collector received the filters exactly
        assert queries[0]["q"] == "psu failure" and queries[0]["ip"] == "10.89.0.0/24"
        assert queries[0]["since_minutes"] == 60 and queries[0]["max_severity"] == 3 and queries[0]["limit"] == 2
        assert d["stored_centrally"] is False and d["effective_upload_logs"] is False
        assert d["count"] == 2 and d["total"] == 3 and d["truncated"] is True
        assert [i["message"] for i in d["items"]] == ["PSU failure: secret line 2", "PSU failure: secret line 1"]
        assert d["items"][0]["device_name"] == "sg-db01-xcc" and d["items"][0]["severity_name"] == "crit"
        assert d["agents"][0]["status"] == "ok" and d["agents"][0]["store_rows"] == 99
        # nothing persisted: no ClickHouse rows, broker emptied, audit row without log text
        assert env.logs_inserted == [] and broker.queries == {}
        audits = await env.all(select(AuditLog).where(AuditLog.action == "logs.local_query"))
        assert len(audits) == 1
        a = audits[0]
        assert a.detail["row_count"] == 2 and a.detail["outcome"] == "ok" and a.detail["filters"]["q"] == "psu failure"
        assert a.user_email == "admin@netwatch.example.com" and a.target_id == str(env.site_id)
        assert "secret" not in json.dumps(a.detail)
        dump = await env.scalar(text("SELECT group_concat(detail) FROM audit_logs"))
        assert "secret line" not in (dump or "")

    asyncio.run(body())


def test_collector_timeout_offline_and_old_versions(tmp_path, monkeypatch):
    async def body():
        env = await make_env(tmp_path, monkeypatch, timeout=0.3)
        # online agent that never polls (old collector version): clear 504 after the timeout
        r = await env.client.post(f"/api/sites/{env.site_id}/local-logs/query", json={"q": "x"})
        assert r.status_code == 504
        assert "did not answer" in r.json()["detail"] and "older than remote log search" in r.json()["detail"]
        assert broker.queries == {}
        # collector reports an error
        task = asyncio.create_task(fake_collector(env, rows=[], error="local log store not available"))
        await asyncio.sleep(0.05)
        r = await env.client.post(f"/api/sites/{env.site_id}/local-logs/query", json={})
        await task
        assert r.status_code == 504 and "local log store not available" in r.json()["detail"]
        # no online collector at all: immediate 409
        async with __import__("app.db", fromlist=["x"]).SessionLocal() as s:
            (await s.get(Agent, env.agent_id)).status = "offline"
            await s.commit()
        r = await env.client.post(f"/api/sites/{env.site_id}/local-logs/query", json={})
        assert r.status_code == 409 and "No online collector" in r.json()["detail"]
        outcomes = [a.detail["outcome"] for a in await env.all(
            select(AuditLog).where(AuditLog.action == "logs.local_query").order_by(AuditLog.id))]
        assert outcomes == ["failed", "failed", "no_online_collector"]
        # late result for a query that is gone
        r = await env.client.post("/agent/v1/log-queries/deadbeef/result", json={"rows": []})
        assert r.status_code == 410

    asyncio.run(body())


def test_tenant_scoping_and_validation(tmp_path, monkeypatch):
    async def body():
        env = await make_env(tmp_path, monkeypatch, timeout=0.2)
        from app import db as dbmod

        async with dbmod.SessionLocal() as s:
            other = Tenant(name="Acme")
            s.add(other)
            await s.flush()
            s.add(Site(tenant_id=other.id, name="HK-DC1"))
            outsider = User(email="viewer@acme.example.com", password_hash="x", role="viewer", tenant_id=other.id)
            insider = User(email="viewer@globex.example.com", password_hash="x", role="viewer",
                           tenant_id=env.tenant_id)
            s.add_all([outsider, insider])
            await s.commit()
            out_id, in_id = outsider.id, insider.id

        def as_user(uid):
            async def _u():
                async with dbmod.SessionLocal() as s:
                    return await s.get(User, uid)
            env.app.dependency_overrides[current_user] = _u

        as_user(out_id)
        r = await env.client.post(f"/api/sites/{env.site_id}/local-logs/query", json={})
        assert r.status_code == 404  # another tenant's site does not exist for this viewer
        as_user(in_id)
        task = asyncio.create_task(fake_collector(env))
        await asyncio.sleep(0.05)
        r = await env.client.post(f"/api/sites/{env.site_id}/local-logs/query", json={})
        await task
        assert r.status_code == 200 and r.json()["count"] == 3  # customer viewer: own tenant's site
        assert (await env.client.post(f"/api/sites/{env.site_id}/local-logs/query",
                                      json={"limit": 501})).status_code == 422
        assert (await env.client.post("/api/sites/9999/local-logs/query", json={})).status_code == 404

    asyncio.run(body())
