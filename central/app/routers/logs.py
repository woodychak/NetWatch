import csv
import io
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import clickhouse
from ..db import get_db
from ..ingest import SEVERITY_NAMES
from ..models import Device, Site, User
from ..security import current_user, tenant_scope

router = APIRouter(prefix="/api/logs", tags=["logs"])

SELECT_COLS = "ts, tenant_id, site_id, device_id, source_ip, hostname, app_name, facility, severity, message"


def _like_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def build_where(user: User, *, start: datetime | None, end: datetime | None, ip: str | None, q: str | None,
                tenant_id: int | None, site_id: int | None, device_id: int | None,
                max_severity: int | None) -> tuple[str, dict]:
    now = datetime.now(timezone.utc)
    end = end or now
    start = start or (end - timedelta(hours=24))
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    clauses = ["ts >= {start:DateTime64(3, 'UTC')}", "ts <= {end:DateTime64(3, 'UTC')}"]
    params: dict = {"start": start, "end": end}
    scope = tenant_scope(user)
    if scope is not None:
        clauses.append("tenant_id = {scope:UInt32}")
        params["scope"] = scope
    if tenant_id:
        clauses.append("tenant_id = {tenant_id:UInt32}")
        params["tenant_id"] = tenant_id
    if site_id:
        clauses.append("site_id = {site_id:UInt32}")
        params["site_id"] = site_id
    if device_id:
        clauses.append("device_id = {device_id:UInt32}")
        params["device_id"] = device_id
    if max_severity is not None:
        clauses.append("severity <= {sev:UInt8}")
        params["sev"] = max_severity
    if ip:
        ip = ip.strip()
        if "/" in ip:
            clauses.append("isIPAddressInRange(source_ip, {cidr:String})")
            params["cidr"] = ip
        elif ip.endswith("*"):
            clauses.append("startsWith(source_ip, {ipp:String})")
            params["ipp"] = ip.rstrip("*")
        else:
            clauses.append("source_ip = {ip:String}")
            params["ip"] = ip
    if q:
        # every whitespace separated term must appear (case-insensitive)
        for i, term in enumerate(q.split()[:8]):
            clauses.append(f"lower(message) LIKE {{q{i}:String}}")
            params[f"q{i}"] = f"%{_like_escape(term.lower())}%"
    return " AND ".join(clauses), params


async def _names(db: AsyncSession, user: User):
    q = select(Device.id, Device.name)
    sq = select(Site.id, Site.name)
    if (scope := tenant_scope(user)) is not None:
        q = q.join(Site, Device.site_id == Site.id).where(Site.tenant_id == scope)
        sq = sq.where(Site.tenant_id == scope)
    return dict((await db.execute(q)).all()), dict((await db.execute(sq)).all())


def _row(r, devices, sites) -> dict:
    ts, tid, sid, did, ip, host, app, fac, sev, msg = r
    return {"ts": ts.replace(tzinfo=timezone.utc).isoformat() if ts.tzinfo is None else ts.isoformat(),
            "tenant_id": tid, "site_id": sid, "site_name": sites.get(sid), "device_id": did or None,
            "device_name": devices.get(did), "source_ip": ip, "hostname": host, "app_name": app,
            "facility": fac, "severity": sev, "severity_name": SEVERITY_NAMES[sev], "message": msg}


class Filters:
    def __init__(self, start: datetime | None = Query(None, alias="from"), end: datetime | None = Query(None, alias="to"),
                 ip: str | None = None, q: str | None = None, tenant_id: int | None = None,
                 site_id: int | None = None, device_id: int | None = None,
                 max_severity: int | None = Query(None, ge=0, le=7)):
        self.kw = dict(start=start, end=end, ip=ip, q=q, tenant_id=tenant_id, site_id=site_id,
                       device_id=device_id, max_severity=max_severity)


@router.get("")
async def search(f: Filters = Depends(), limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0, le=100000),
                 user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        where, params = build_where(user, **f.kw)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    res = await clickhouse.query(
        f"SELECT {SELECT_COLS} FROM logs WHERE {where} ORDER BY ts DESC LIMIT {limit} OFFSET {offset}", params)
    total = (await clickhouse.query(f"SELECT count() FROM logs WHERE {where}", params)).result_rows[0][0]
    devices, sites = await _names(db, user)
    return {"total": total, "limit": limit, "offset": offset,
            "items": [_row(r, devices, sites) for r in res.result_rows]}


@router.get("/export.csv")
async def export_csv(f: Filters = Depends(), user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    where, params = build_where(user, **f.kw)
    res = await clickhouse.query(f"SELECT {SELECT_COLS} FROM logs WHERE {where} ORDER BY ts DESC LIMIT 50000", params)
    devices, sites = await _names(db, user)

    def gen():
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["timestamp_utc", "site", "device", "source_ip", "hostname", "app", "severity", "message"])
        for i, r in enumerate(res.result_rows):
            d = _row(r, devices, sites)
            w.writerow([d["ts"], d["site_name"], d["device_name"] or "", d["source_ip"], d["hostname"],
                        d["app_name"], d["severity_name"], d["message"]])
            if i % 1000 == 0:
                yield buf.getvalue()
                buf.seek(0)
                buf.truncate()
        yield buf.getvalue()

    name = f"netwatch-logs-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.csv"
    return StreamingResponse(gen(), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/histogram")
async def histogram(f: Filters = Depends(), user: User = Depends(current_user)):
    where, params = build_where(user, **f.kw)
    # size buckets on the span that actually has data, so a fresh install still gets a useful chart
    first = (await clickhouse.query(f"SELECT min(ts), count() FROM logs WHERE {where}", params)).result_rows[0]
    start = params["start"]
    if first[1] and first[0]:
        start = max(start, first[0].replace(tzinfo=timezone.utc) if first[0].tzinfo is None else first[0])
    span = (params["end"] - start).total_seconds()
    bucket = max(10, int(span / 60))
    res = await clickhouse.query(
        f"SELECT toStartOfInterval(ts, INTERVAL {bucket} SECOND) AS b, countIf(severity <= 3), count() "
        f"FROM logs WHERE {where} GROUP BY b ORDER BY b", params)
    got = {int(b.replace(tzinfo=timezone.utc).timestamp()): (e, t) for b, e, t in res.result_rows}
    first_b = int(start.timestamp()) // bucket * bucket
    last_b = int(params["end"].timestamp()) // bucket * bucket
    items = []
    for ts in range(first_b, last_b + 1, bucket):  # zero-fill empty buckets
        e, t = got.get(ts, (0, 0))
        items.append({"t": datetime.fromtimestamp(ts, timezone.utc).isoformat(), "errors": e, "total": t})
    return {"bucket_seconds": bucket, "items": items[-400:]}
