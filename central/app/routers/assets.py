"""IT asset register. Admins: all tenants, full edit. Viewers: own tenant, read-only (incl. exports).
Every change is audited with old and new values."""
import base64
import csv
import io
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit
from ..assets import (COLUMNS, HEADER_KEYS, STATUS_LABELS, TYPE_LABELS, diff, parse_cost, parse_date, parse_status,
                      parse_type, serialize, snapshot, today)
from ..db import get_db
from ..models import Asset, Device, Site, Tenant, User
from ..schemas import AssetImportIn, AssetIn
from ..security import current_user, ensure_tenant, require_admin, tenant_scope

router = APIRouter(prefix="/api/assets", tags=["assets"])

SORTS = {
    "asset_tag": Asset.asset_tag, "name": Asset.name, "asset_type": Asset.asset_type, "status": Asset.status,
    "tenant": Tenant.name, "site": Site.name, "brand": Asset.brand, "model": Asset.model, "ip": Asset.ip,
    "location": Asset.location, "assigned_user": Asset.assigned_user, "purchase_date": Asset.purchase_date,
    "warranty_expiry": Asset.warranty_expiry, "cost": Asset.cost, "updated_at": Asset.updated_at,
}
EXPORT_MAX = 50_000


def _base_query():
    return (select(Asset, Tenant.name, Site.name, Device.name)
            .join(Tenant, Asset.tenant_id == Tenant.id)
            .outerjoin(Site, Asset.site_id == Site.id)
            .outerjoin(Device, Asset.device_id == Device.id))


class Filters:
    """Query-string filters shared by the list and both exports."""

    def __init__(self, q: str = "", tenant_id: int | None = None, site_id: int | None = None,
                 type: str = Query("", alias="type"), status: str = "",
                 warranty: str = Query("", pattern="^(|expired|expiring|ok|none)$"),
                 sort: str = "asset_tag", order: str = Query("asc", pattern="^(asc|desc)$")) -> None:
        self.q, self.tenant_id, self.site_id, self.type, self.status = q.strip(), tenant_id, site_id, type, status
        self.warranty, self.sort, self.order = warranty, sort, order

    def apply(self, query, user: User):
        if (scope := tenant_scope(user)) is not None:
            query = query.where(Asset.tenant_id == scope)
        if self.tenant_id:
            query = query.where(Asset.tenant_id == self.tenant_id)
        if self.site_id:
            query = query.where(Asset.site_id == self.site_id)
        if self.type:
            query = query.where(Asset.asset_type.in_([t for t in self.type.split(",") if t]))
        if self.status:
            query = query.where(Asset.status.in_([s for s in self.status.split(",") if s]))
        if self.warranty:
            d0, d90 = today(), today() + timedelta(days=90)
            query = query.where({
                "expired": Asset.warranty_expiry < d0,
                "expiring": Asset.warranty_expiry.between(d0, d90),
                "ok": Asset.warranty_expiry > d90,
                "none": Asset.warranty_expiry.is_(None),
            }[self.warranty])
        if self.q:
            for term in self.q.split()[:8]:
                like = f"%{term.lower()}%"
                query = query.where(or_(*(func.lower(c).like(like) for c in (
                    Asset.asset_tag, Asset.name, Asset.brand, Asset.model, Asset.serial_number, Asset.ip, Asset.mac,
                    Asset.hostname, Asset.location, Asset.assigned_user, Asset.supplier, Asset.notes))))
        return query

    def ordered(self, query):
        if self.sort not in SORTS:
            raise HTTPException(422, f"sort must be one of: {', '.join(SORTS)}")
        col = SORTS[self.sort]
        primary = col.desc() if self.order == "desc" else col.asc()
        return query.order_by(primary.nulls_last(), Asset.asset_tag.asc(), Asset.id.asc())


def _out(row) -> dict:
    a, tname, sname, dname = row
    return serialize(a, tname, sname, dname)


@router.get("")
async def list_assets(f: Filters = Depends(), limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0),
                      user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    q = f.apply(_base_query(), user)
    total = (await db.execute(select(func.count()).select_from(q.subquery()))).scalar_one()
    rows = (await db.execute(f.ordered(q).limit(limit).offset(offset))).all()
    return {"total": total, "items": [_out(r) for r in rows], "limit": limit, "offset": offset,
            "types": TYPE_LABELS, "statuses": STATUS_LABELS}


async def _get(db: AsyncSession, user: User, asset_id: int):
    row = (await db.execute(_base_query().where(Asset.id == asset_id))).first()
    if row is None:
        raise HTTPException(404, "Not found")
    ensure_tenant(user, row[0].tenant_id)  # other tenants' assets do not exist for a viewer
    return row


@router.get("/{asset_id:int}")
async def get_asset(asset_id: int, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    return _out(await _get(db, user, asset_id))


async def _check_refs(db: AsyncSession, body: AssetIn) -> None:
    if not await db.get(Tenant, body.tenant_id):
        raise HTTPException(400, "Unknown tenant")
    if body.site_id is not None:
        s = await db.get(Site, body.site_id)
        if s is None or s.tenant_id != body.tenant_id:
            raise HTTPException(400, "Site does not belong to this tenant")
    if body.device_id is not None:
        d = await db.get(Device, body.device_id)
        s = await db.get(Site, d.site_id) if d else None
        if s is None or s.tenant_id != body.tenant_id:
            raise HTTPException(400, "Linked device does not belong to this tenant")


async def _tag_taken(db: AsyncSession, tenant_id: int, tag: str, exclude: int | None = None) -> bool:
    q = select(Asset.id).where(Asset.tenant_id == tenant_id, func.lower(Asset.asset_tag) == tag.lower())
    if exclude is not None:
        q = q.where(Asset.id != exclude)
    return (await db.execute(q)).first() is not None


def _assign(a: Asset, body: AssetIn) -> None:
    for k, v in body.model_dump(exclude={"tenant_id"}).items():
        setattr(a, k, v)


@router.post("", status_code=201)
async def create_asset(body: AssetIn, request: Request, user: User = Depends(require_admin),
                       db: AsyncSession = Depends(get_db)):
    await _check_refs(db, body)
    if await _tag_taken(db, body.tenant_id, body.asset_tag):
        raise HTTPException(409, f"Asset tag {body.asset_tag} already exists for this tenant")
    a = Asset(tenant_id=body.tenant_id)
    _assign(a, body)
    db.add(a)
    try:
        await db.flush()
    except IntegrityError:
        raise HTTPException(409, f"Asset tag {body.asset_tag} already exists for this tenant")
    await audit.record(db, "asset.create", user=user, target_type="asset", target_id=a.id,
                       detail={"tenant_id": a.tenant_id, "asset_tag": a.asset_tag, "old": None, "new": snapshot(a)},
                       request=request)
    return _out(await _get(db, user, a.id))


@router.put("/{asset_id:int}")
async def update_asset(asset_id: int, body: AssetIn, request: Request, user: User = Depends(require_admin),
                       db: AsyncSession = Depends(get_db)):
    a = await db.get(Asset, asset_id)
    if a is None:
        raise HTTPException(404, "Not found")
    if body.tenant_id != a.tenant_id:
        raise HTTPException(400, "Moving an asset to another tenant is not supported")
    await _check_refs(db, body)
    if await _tag_taken(db, a.tenant_id, body.asset_tag, exclude=a.id):
        raise HTTPException(409, f"Asset tag {body.asset_tag} already exists for this tenant")
    old = snapshot(a)
    _assign(a, body)
    changes = diff(old, snapshot(a))
    if changes:
        await audit.record(db, "asset.update", user=user, target_type="asset", target_id=a.id,
                           detail={"tenant_id": a.tenant_id, "asset_tag": a.asset_tag, "changes": changes},
                           request=request)
    else:
        await db.commit()
    return _out(await _get(db, user, a.id))


@router.delete("/{asset_id:int}", status_code=204)
async def delete_asset(asset_id: int, request: Request, user: User = Depends(require_admin),
                       db: AsyncSession = Depends(get_db)):
    a = await db.get(Asset, asset_id)
    if a is None:
        raise HTTPException(404, "Not found")
    old = snapshot(a)
    await db.delete(a)
    await audit.record(db, "asset.delete", user=user, target_type="asset", target_id=asset_id,
                       detail={"tenant_id": a.tenant_id, "asset_tag": old["asset_tag"], "old": old, "new": None},
                       request=request)
    return Response(status_code=204)


# ------------------------------------------------------------------ export
async def _export_rows(db: AsyncSession, user: User, f: Filters) -> list[dict]:
    rows = (await db.execute(f.ordered(f.apply(_base_query(), user)).limit(EXPORT_MAX))).all()
    out = []
    for r in rows:
        d = _out(r)
        a = r[0]
        d["purchase_date"], d["warranty_expiry"] = a.purchase_date, a.warranty_expiry  # real dates
        out.append(d)
    return out


def _filename(ext: str) -> str:
    return f"netwatch-assets-{today().strftime('%Y%m%d')}.{ext}"


@router.get("/export.csv")
async def export_csv(f: Filters = Depends(), user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    rows = await _export_rows(db, user, f)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([h for h, _, _ in COLUMNS])
    for d in rows:
        w.writerow(["" if d[k] is None else (d[k].isoformat() if kind == "date" else d[k]) for _, k, kind in COLUMNS])
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",  # BOM: Excel opens UTF-8 correctly
                    headers={"Content-Disposition": f'attachment; filename="{_filename("csv")}"'})


@router.get("/export.xlsx")
async def export_xlsx(f: Filters = Depends(), user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    rows = await _export_rows(db, user, f)
    wb = Workbook()
    ws = wb.active
    ws.title = "Assets"
    ws.append([h for h, _, _ in COLUMNS])
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="E6F0FC")
    widths = [len(h) for h, _, _ in COLUMNS]
    for d in rows:
        values = []
        for i, (_, k, kind) in enumerate(COLUMNS):
            v = d[k]
            values.append(v)
            text = v.isoformat() if kind == "date" and v else (f"{v:,.2f}" if kind == "money" and v is not None else
                                                                "" if v is None else str(v))
            widths[i] = max(widths[i], min(len(text), 60))
        ws.append(values)
    for i, (_, _, kind) in enumerate(COLUMNS, 1):
        if kind in ("date", "money"):
            fmt = "yyyy-mm-dd" if kind == "date" else "#,##0.00"
            for (cell,) in ws.iter_rows(min_row=2, min_col=i, max_col=i):
                cell.number_format = fmt
        ws.column_dimensions[get_column_letter(i)].width = widths[i - 1] + 2  # auto-fit
    ws.freeze_panes = "A2"  # header row stays visible
    ws.auto_filter.ref = ws.dimensions
    buf = io.BytesIO()
    wb.save(buf)
    return Response(buf.getvalue(),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{_filename("xlsx")}"'})


# ------------------------------------------------------------------ import
def _read_rows(body: AssetImportIn) -> list[dict]:
    if body.format == "csv":
        text = body.content.lstrip("﻿")
        reader = csv.reader(io.StringIO(text))
        table = [r for r in reader]
    else:
        from openpyxl import load_workbook
        try:
            wb = load_workbook(io.BytesIO(base64.b64decode(body.content)), read_only=True, data_only=True)
        except Exception:
            raise HTTPException(400, "Not a valid .xlsx file")
        table = [list(r) for r in wb.active.iter_rows(values_only=True)]
    if not table:
        raise HTTPException(400, "The file is empty")
    keys = [HEADER_KEYS.get(str(h or "").strip().lower()) for h in table[0]]
    if "asset_tag" not in keys or "name" not in keys:
        raise HTTPException(400, "Header row must include at least 'Asset tag' and 'Name'")
    rows = []
    for n, r in enumerate(table[1:], 2):
        if all(c is None or str(c).strip() == "" for c in r):
            continue
        rows.append({"_row": n, **{k: r[i] for i, k in enumerate(keys) if k and i < len(r)}})
    return rows


def _s(v) -> str:
    return "" if v is None else str(v).strip()


@router.post("/import")
async def import_assets(body: AssetImportIn, request: Request, user: User = Depends(require_admin),
                        db: AsyncSession = Depends(get_db)):
    rows = _read_rows(body)
    tenants = {t.name.lower(): t for t in (await db.execute(select(Tenant))).scalars()}
    tenants_by_id = {t.id: t for t in tenants.values()}
    sites = {(s.tenant_id, s.name.lower()): s for s in (await db.execute(select(Site))).scalars()}
    devices = {}
    for d, tid in (await db.execute(select(Device, Site.tenant_id).join(Site, Device.site_id == Site.id))).all():
        devices[(tid, d.name.lower())] = d
    existing = {(a.tenant_id, a.asset_tag.lower()): a for a in (await db.execute(select(Asset))).scalars()}

    errors, plan, seen = [], [], set()
    for r in rows:
        n = r["_row"]
        try:
            if _s(r.get("tenant_name")):
                t = tenants.get(_s(r["tenant_name"]).lower())
                if t is None:
                    raise ValueError(f"unknown tenant {r['tenant_name']!r}")
            elif body.tenant_id and body.tenant_id in tenants_by_id:
                t = tenants_by_id[body.tenant_id]
            else:
                raise ValueError("no Tenant column value and no default tenant chosen")
            tag = _s(r.get("asset_tag"))
            if (t.id, tag.lower()) in seen:
                raise ValueError(f"asset tag {tag!r} appears more than once in the file")
            seen.add((t.id, tag.lower()))
            cur = existing.get((t.id, tag.lower()))
            data = snapshot(cur) if cur else {}
            if cur is not None:
                data["cost"] = cur.cost  # keep the exact Decimal
            data["tenant_id"] = t.id
            for k in ("asset_tag", "name", "brand", "model", "serial_number", "ip", "mac", "hostname", "location",
                      "assigned_user", "supplier", "notes"):
                if k in r:
                    data[k] = _s(r[k])
            if "type_label" in r:
                data["asset_type"] = parse_type(_s(r["type_label"]) or "other")
            if "status_label" in r:
                data["status"] = parse_status(_s(r["status_label"]) or "in_use")
            if "site_name" in r:
                sn = _s(r["site_name"])
                if sn and (t.id, sn.lower()) not in sites:
                    raise ValueError(f"unknown site {sn!r} for tenant {t.name}")
                data["site_id"] = sites[(t.id, sn.lower())].id if sn else None
            if "device_name" in r:
                dn = _s(r["device_name"])
                if dn and (t.id, dn.lower()) not in devices:
                    raise ValueError(f"unknown linked device {dn!r} for tenant {t.name}")
                data["device_id"] = devices[(t.id, dn.lower())].id if dn else None
            for k in ("purchase_date", "warranty_expiry"):
                if k in r:
                    data[k] = parse_date(r[k])
            if "cost" in r:
                data["cost"] = parse_cost(r["cost"])
            valid = AssetIn(**data)
            plan.append((n, t, cur, valid))
        except ValidationError as exc:
            errors.append({"row": n, "error": "; ".join(f"{e['loc'][-1]}: {e['msg']}" for e in exc.errors())})
        except ValueError as exc:
            errors.append({"row": n, "error": str(exc)})

    created, updated, unchanged = [], [], []
    for n, t, cur, valid in plan:
        if cur is None:
            created.append(valid.asset_tag)
        else:
            probe = Asset(tenant_id=cur.tenant_id)
            _assign(probe, valid)
            (updated if diff(snapshot(cur), snapshot(probe)) else unchanged).append(valid.asset_tag)
    result = {"dry_run": body.dry_run, "rows": len(rows), "created": created, "updated": updated,
              "unchanged": unchanged, "errors": errors}
    if errors:
        return JSONResponse({**result, "imported": False,
                             "detail": f"{len(errors)} row(s) have errors; nothing was imported"},
                            status_code=200 if body.dry_run else 400)
    if body.dry_run or not (created or updated):
        return {**result, "imported": False}

    changes = []
    for n, t, cur, valid in plan:
        if cur is None:
            a = Asset(tenant_id=t.id)
            _assign(a, valid)
            db.add(a)
            changes.append({"tenant_id": t.id, "asset_tag": valid.asset_tag, "old": None, "new": snapshot(a)})
        else:
            old = snapshot(cur)
            _assign(cur, valid)
            ch = diff(old, snapshot(cur))
            if ch:
                changes.append({"tenant_id": t.id, "asset_tag": valid.asset_tag, "changes": ch})
    await db.flush()
    await audit.record(db, "asset.import", user=user, target_type="asset", target_id="",
                       detail={"format": body.format, "created": len(created), "updated": len(updated),
                               "items": changes}, request=request)
    return {**result, "imported": True}
