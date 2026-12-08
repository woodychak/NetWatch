import asyncio
from datetime import datetime, timedelta, timezone

from app.models import Site, UrlMonitor
from app.schemas import UrlCheckIn
from app.webmon import apply_check

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


class FakeEngine:
    def __init__(self):
        self.calls = []

    async def on_website_down(self, db, site, m):
        self.calls.append(("down", m.down_since))

    async def on_website_recovered(self, db, site, m, downtime):
        self.calls.append(("recovered", downtime))

    async def on_ssl_expiry(self, db, site, m, days_left):
        self.calls.append(("ssl", round(days_left)))


def monitor(**kw):
    m = UrlMonitor(name="shop", url="http://shop.test/", status="unknown", down_since=None, down_alerted=False,
                   down_threshold_seconds=300, ssl_warn_days=14, ssl_expires_at=None, ssl_alerted_for=None,
                   interval_seconds=60)
    for k, v in kw.items():
        setattr(m, k, v)
    return m


def check(offset_s, ok, **kw):
    return UrlCheckIn(monitor_id=1, ts=T0 + timedelta(seconds=offset_s), ok=ok, status_code=200 if ok else 503,
                      response_ms=12.0, **kw)


def run(m, checks):
    eng, site = FakeEngine(), Site(id=1, tenant_id=1, name="s")
    for c in checks:
        asyncio.run(apply_check(None, site, m, c, eng))
    return eng


def test_brief_blip_never_alerts():
    m = monitor()
    eng = run(m, [check(0, True), check(60, False), check(120, False), check(180, True)])
    assert eng.calls == []
    assert m.status == "up" and m.down_since is None


def test_failing_until_threshold_then_down_once():
    m = monitor()
    eng = run(m, [check(0, False), check(60, False)])
    assert m.status == "failing" and eng.calls == []
    run_more = run(m, [check(300, False), check(360, False), check(420, False)])
    assert m.status == "down"
    assert [c[0] for c in run_more.calls] == ["down"]


def test_recovered_reports_downtime():
    m = monitor()
    eng = run(m, [check(0, False), check(300, False), check(900, True)])
    assert [c[0] for c in eng.calls] == ["down", "recovered"]
    assert eng.calls[1][1] == timedelta(seconds=900)
    assert m.status == "up" and not m.down_alerted


def test_zero_threshold_alerts_immediately():
    m = monitor(down_threshold_seconds=0)
    eng = run(m, [check(0, False)])
    assert eng.calls[0][0] == "down"


def test_ssl_reminder_once_per_certificate():
    now = datetime.now(timezone.utc)
    m = monitor(url="https://x.test/")
    exp = now + timedelta(days=7)
    eng = run(m, [check(0, True, ssl_expires_at=exp), check(60, True, ssl_expires_at=exp)])
    assert eng.calls == [("ssl", 7)]
    # renewed certificate far in the future -> no reminder, cycle reset
    eng2 = run(m, [check(120, True, ssl_expires_at=now + timedelta(days=200))])
    assert eng2.calls == [] and m.ssl_alerted_for is None
