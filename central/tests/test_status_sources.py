"""Device status with SNMP + Redfish: failures tracked per (device, source); a device is DOWN only when every
enabled source has failed device_down_after_failures (2) times in a row; one healthy source keeps it up."""
import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update

from app import db as dbmod, status
from app.models import AlertEvent, Device

from .test_vendor_profiles import make_env, metric, post

T0 = datetime.now(timezone.utc)


def at(cycle: int) -> datetime:
    return T0 + timedelta(seconds=30 * cycle)


def fail(env, source, cycle, error="timeout"):
    m = metric(env, {}, source, ts=at(cycle), reachable=False)
    m["error"] = error
    return m


def ok(env, source, cycle, data=None):
    return metric(env, data if data is not None else {"health": "OK"}, source, ts=at(cycle))


async def dual_env(tmp_path, monkeypatch, snmp=True, redfish=True):
    env = await make_env(tmp_path, monkeypatch)
    async with dbmod.SessionLocal() as s:
        await s.execute(update(Device).values(poll_snmp=snmp, poll_redfish=redfish))
        await s.commit()
    return env


async def device(env):
    return (await env.all(select(Device)))[0]


async def down_alerts(env):
    return [e.title for e in await env.all(select(AlertEvent).order_by(AlertEvent.id))
            if e.title.startswith(("Device DOWN", "Device RECOVERED"))]


def test_redfish_failing_while_snmp_answers_never_marks_down(tmp_path, monkeypatch):
    async def body():
        env = await dual_env(tmp_path, monkeypatch)
        for c in range(8):  # Redfish times out every cycle, SNMP is fine
            await post(env, ok(env, "snmp", c), fail(env, "redfish", c, "Redfish: ReadTimeout"))
            dev = await device(env)
            assert dev.status == "up", (c, dev.status_reason)
        assert "redfish unreachable: Redfish: ReadTimeout" in dev.status_reason
        assert status._failures[(dev.id, "redfish")] == 8 and (dev.id, "snmp") not in status._failures
        assert await down_alerts(env) == []
        await post(env, ok(env, "snmp", 9), ok(env, "redfish", 9))  # Redfish back: note cleared
        dev = await device(env)
        assert dev.status == "up" and dev.status_reason == "" and not status._failures

    asyncio.run(body())


def test_snmp_failing_while_redfish_answers_never_marks_down(tmp_path, monkeypatch):
    async def body():
        env = await dual_env(tmp_path, monkeypatch)
        for c in range(0, 10, 2):
            await post(env, fail(env, "snmp", c), ok(env, "redfish", c))
            await post(env, fail(env, "snmp", c + 1))  # even a separate batch with only the SNMP failure
        dev = await device(env)
        assert dev.status == "up" and "snmp unreachable" in dev.status_reason
        assert await down_alerts(env) == []

    asyncio.run(body())


def test_failures_in_different_sources_do_not_add_up(tmp_path, monkeypatch):
    """The 0.6.0 flap: Redfish fails in one cycle, SNMP in the next (iDRAC busy) -> shared counter hit 2."""
    async def body():
        env = await dual_env(tmp_path, monkeypatch)
        await post(env, ok(env, "snmp", 0), ok(env, "redfish", 0))
        for c in range(1, 13, 2):
            await post(env, ok(env, "snmp", c), fail(env, "redfish", c))
            await post(env, fail(env, "snmp", c + 1))
            dev = await device(env)
            assert dev.status == "up", dev.status_reason
            assert status._failures[(dev.id, "snmp")] == 1 and status._failures[(dev.id, "redfish")] == 1
            assert "snmp 1/2, redfish 1/2 failed polls" in dev.status_reason
            await post(env, ok(env, "redfish", c + 1))
            assert (await device(env)).status == "up"
        assert await down_alerts(env) == []

    asyncio.run(body())


def test_one_failed_poll_per_source_counts_once(tmp_path, monkeypatch):
    async def body():
        env = await dual_env(tmp_path, monkeypatch)
        await post(env, ok(env, "snmp", 0), ok(env, "redfish", 0))
        both = (fail(env, "snmp", 1), fail(env, "redfish", 1))
        await post(env, *both)
        await post(env, *both)  # the same batch delivered again (collector retry): not a second failure
        dev = await device(env)
        assert status._failures == {(dev.id, "snmp"): 1, (dev.id, "redfish"): 1}
        assert dev.status == "up" and await down_alerts(env) == []

    asyncio.run(body())


def test_down_only_when_all_sources_failed_threshold_then_recovers(tmp_path, monkeypatch):
    async def body():
        env = await dual_env(tmp_path, monkeypatch)
        await post(env, ok(env, "snmp", 0), ok(env, "redfish", 0))
        await post(env, fail(env, "snmp", 1), fail(env, "redfish", 1))
        assert (await device(env)).status == "up"
        await post(env, fail(env, "snmp", 2))  # SNMP at 2/2, Redfish still 1/2: not yet
        assert (await device(env)).status == "up"
        await post(env, fail(env, "redfish", 2))  # both at 2/2: down
        dev = await device(env)
        assert dev.status == "down" and "snmp: timeout" in dev.status_reason and "redfish: timeout" in dev.status_reason
        assert await down_alerts(env) == ["Device DOWN: sg-db01-xcc (10.89.0.22)"]
        await post(env, fail(env, "snmp", 3), fail(env, "redfish", 3))  # stays down, no second alert
        assert (await device(env)).status == "down" and len(await down_alerts(env)) == 1
        await post(env, ok(env, "redfish", 4))  # one source back is enough
        dev = await device(env)
        assert dev.status == "up" and "snmp unreachable" in dev.status_reason
        assert await down_alerts(env) == ["Device DOWN: sg-db01-xcc (10.89.0.22)",
                                          "Device RECOVERED: sg-db01-xcc (10.89.0.22)"]

    asyncio.run(body())


def test_single_source_device_still_goes_down_after_threshold(tmp_path, monkeypatch):
    async def body():
        env = await dual_env(tmp_path, monkeypatch, snmp=False, redfish=True)
        await post(env, ok(env, "redfish", 0))
        await post(env, fail(env, "redfish", 1))
        assert (await device(env)).status == "up"
        await post(env, fail(env, "redfish", 2))
        assert (await device(env)).status == "down"
        assert await down_alerts(env) == ["Device DOWN: sg-db01-xcc (10.89.0.22)"]

    asyncio.run(body())


def test_stale_peer_does_not_keep_device_up(tmp_path, monkeypatch):
    """SNMP enabled but silent for longer than SOURCE_STALE_SECONDS: Redfish failures alone decide."""
    async def body():
        env = await dual_env(tmp_path, monkeypatch)
        await post(env, ok(env, "snmp", 0), ok(env, "redfish", 0))
        late = status.SOURCE_STALE_SECONDS // 30 + 2
        await post(env, fail(env, "redfish", late))
        await post(env, fail(env, "redfish", late + 1))
        assert (await device(env)).status == "down"

    asyncio.run(body())
