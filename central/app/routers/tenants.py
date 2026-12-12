from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit, serialize
from ..db import get_db
from ..models import Site, Tenant, User
from ..schemas import SiteIn, TenantIn
from ..security import current_user, ensure_tenant, require_admin, tenant_scope

router = APIRouter(prefix="/api", tags=["tenants"])


@router.get("/tenants")
async def list_tenants(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    q = select(Tenant).order_by(Tenant.name)
    if (scope := tenant_scope(user)) is not None:
        q = q.where(Tenant.id == scope)
    return [serialize.tenant(t) for t in (await db.execute(q)).scalars()]


@router.post("/tenants", status_code=201)
async def create_tenant(body: TenantIn, request: Request, user: User = Depends(require_admin),
                        db: AsyncSession = Depends(get_db)):
    t = Tenant(**body.model_dump())
    db.add(t)
    try:
        await db.flush()
    except IntegrityError:
        raise HTTPException(409, "Tenant name already exists")
    await audit.record(db, "tenant.create", user=user, target_type="tenant", target_id=t.id,
                       detail=body.model_dump(), request=request)
    return serialize.tenant(t)


@router.put("/tenants/{tenant_id}")
async def update_tenant(tenant_id: int, body: TenantIn, request: Request,
                        user: User = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    t = await db.get(Tenant, tenant_id)
    if not t:
        raise HTTPException(404, "Not found")
    if "upload_logs" not in body.model_fields_set:  # omitted on update = keep current mode
        body.upload_logs = t.upload_logs
    mode_changed = t.upload_logs != body.upload_logs
    old_mode = t.upload_logs
    t.name, t.retention_days, t.upload_logs = body.name, body.retention_days, body.upload_logs
    if mode_changed:
        # every site that inherits (or not - cheap either way) gets the new mode on next heartbeat
        for site in (await db.execute(select(Site).where(Site.tenant_id == t.id))).scalars():
            site.config_version += 1
    await audit.record(db, "tenant.update", user=user, target_type="tenant", target_id=t.id,
                       detail=body.model_dump() | ({"upload_logs_from": old_mode} if mode_changed else {}),
                       request=request)
    return serialize.tenant(t)


@router.delete("/tenants/{tenant_id}", status_code=204)
async def delete_tenant(tenant_id: int, request: Request, user: User = Depends(require_admin),
                        db: AsyncSession = Depends(get_db)):
    t = await db.get(Tenant, tenant_id)
    if not t:
        raise HTTPException(404, "Not found")
    await db.delete(t)
    await audit.record(db, "tenant.delete", user=user, target_type="tenant", target_id=tenant_id,
                       detail={"name": t.name}, request=request)


@router.get("/sites")
async def list_sites(tenant_id: int | None = None, user: User = Depends(current_user),
                     db: AsyncSession = Depends(get_db)):
    q = select(Site, Tenant).join(Tenant).order_by(Tenant.name, Site.name)
    if (scope := tenant_scope(user)) is not None:
        q = q.where(Site.tenant_id == scope)
    if tenant_id:
        q = q.where(Site.tenant_id == tenant_id)
    return [serialize.site(s, t) for s, t in (await db.execute(q)).all()]


@router.post("/sites", status_code=201)
async def create_site(body: SiteIn, request: Request, user: User = Depends(require_admin),
                      db: AsyncSession = Depends(get_db)):
    if not (tenant := await db.get(Tenant, body.tenant_id)):
        raise HTTPException(400, "Unknown tenant")
    s = Site(**body.model_dump())
    db.add(s)
    try:
        await db.flush()
    except IntegrityError:
        raise HTTPException(409, "Site name already exists for this tenant")
    await audit.record(db, "site.create", user=user, target_type="site", target_id=s.id,
                       detail=body.model_dump(), request=request)
    return serialize.site(s, tenant)


@router.put("/sites/{site_id}")
async def update_site(site_id: int, body: SiteIn, request: Request, user: User = Depends(require_admin),
                      db: AsyncSession = Depends(get_db)):
    s = await db.get(Site, site_id)
    if not s:
        raise HTTPException(404, "Not found")
    if body.tenant_id != s.tenant_id:
        raise HTTPException(400, "Moving a site to another tenant is not supported")
    tenant = await db.get(Tenant, s.tenant_id)
    if "upload_logs" not in body.model_fields_set:  # omitted on update = keep (null means inherit)
        body.upload_logs = s.upload_logs
    old_mode = s.upload_logs
    s.name, s.location, s.upload_logs = body.name, body.location, body.upload_logs
    detail = body.model_dump()
    if old_mode != body.upload_logs:
        s.config_version += 1  # push the new log mode to the collector
        detail["upload_logs_from"] = old_mode
    await audit.record(db, "site.update", user=user, target_type="site", target_id=s.id, detail=detail,
                       request=request)
    return serialize.site(s, tenant)


@router.delete("/sites/{site_id}", status_code=204)
async def delete_site(site_id: int, request: Request, user: User = Depends(require_admin),
                      db: AsyncSession = Depends(get_db)):
    s = await db.get(Site, site_id)
    if not s:
        raise HTTPException(404, "Not found")
    await db.delete(s)
    await audit.record(db, "site.delete", user=user, target_type="site", target_id=site_id,
                       detail={"name": s.name}, request=request)


async def get_site_checked(db: AsyncSession, user: User, site_id: int) -> Site:
    s = await db.get(Site, site_id)
    if not s:
        raise HTTPException(404, "Site not found")
    ensure_tenant(user, s.tenant_id)
    return s
