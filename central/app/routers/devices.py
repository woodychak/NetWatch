from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit, serialize
from ..crypto import encrypt
from ..db import get_db
from ..models import Device, Site, Tenant, User
from ..schemas import DeviceIn
from ..security import current_user, ensure_tenant, require_admin, tenant_scope

router = APIRouter(prefix="/api/devices", tags=["devices"])


def _base_query():
    return select(Device, Site.name, Site.tenant_id, Tenant.name).join(Site, Device.site_id == Site.id).join(
        Tenant, Site.tenant_id == Tenant.id)


@router.get("")
async def list_devices(tenant_id: int | None = None, site_id: int | None = None, status: str | None = None,
                       user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    q = _base_query().order_by(Tenant.name, Site.name, Device.name)
    if (scope := tenant_scope(user)) is not None:
        q = q.where(Site.tenant_id == scope)
    if tenant_id:
        q = q.where(Site.tenant_id == tenant_id)
    if site_id:
        q = q.where(Device.site_id == site_id)
    if status:
        q = q.where(Device.status == status)
    return [serialize.device(d, sn, tid, tn) for d, sn, tid, tn in (await db.execute(q)).all()]


@router.get("/{device_id}")
async def get_device(device_id: int, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    row = (await db.execute(_base_query().where(Device.id == device_id))).first()
    if not row:
        raise HTTPException(404, "Not found")
    d, sn, tid, tn = row
    ensure_tenant(user, tid)
    return serialize.device(d, sn, tid, tn)


def _apply(d: Device, body: DeviceIn) -> None:
    for f in ("site_id", "name", "ip", "vendor", "device_type", "model", "poll_snmp", "snmp_version",
              "snmp_port", "poll_redfish", "redfish_url", "redfish_username", "redfish_verify_tls"):
        setattr(d, f, getattr(body, f))
    if body.snmp_community is not None:
        d.snmp_community_enc = encrypt(body.snmp_community)
    if body.redfish_password is not None:
        d.redfish_password_enc = encrypt(body.redfish_password)
    if body.snmp_v3 is not None:
        old = d.snmp_v3 or {}
        v3 = body.snmp_v3
        auth_enc = encrypt(v3.auth_key) if v3.auth_key else old.get("auth_key_enc")
        priv_enc = None if v3.priv_protocol == "NONE" else (encrypt(v3.priv_key) if v3.priv_key else old.get("priv_key_enc"))
        if v3.priv_protocol != "NONE" and priv_enc and not auth_enc:
            raise HTTPException(400, "SNMPv3 privacy (authPriv) needs an auth key as well")
        d.snmp_v3 = {"username": v3.username, "auth_protocol": v3.auth_protocol, "priv_protocol": v3.priv_protocol,
                     "auth_key_enc": auth_enc, "priv_key_enc": priv_enc}


def _audit_detail(body: DeviceIn) -> dict:
    """Never secrets: community, Redfish password and v3 keys are reported as 'replaced' only."""
    detail = body.model_dump(exclude={"snmp_community", "redfish_password", "snmp_v3"})
    for f in ("snmp_community", "redfish_password"):
        if getattr(body, f):
            detail[f] = "replaced"
    if body.snmp_v3:
        detail["snmp_v3"] = {"username": body.snmp_v3.username, "auth_protocol": body.snmp_v3.auth_protocol,
                             "priv_protocol": body.snmp_v3.priv_protocol,
                             "auth_key": "replaced" if body.snmp_v3.auth_key else "kept",
                             "priv_key": "replaced" if body.snmp_v3.priv_key else "kept"}
    return detail


async def bump_site_config(db: AsyncSession, *site_ids: int) -> None:
    for sid in set(site_ids):
        s = await db.get(Site, sid)
        if s:
            s.config_version += 1


@router.post("", status_code=201)
async def create_device(body: DeviceIn, request: Request, user: User = Depends(require_admin),
                        db: AsyncSession = Depends(get_db)):
    if not await db.get(Site, body.site_id):
        raise HTTPException(400, "Unknown site")
    d = Device()
    _apply(d, body)
    db.add(d)
    try:
        await db.flush()
    except IntegrityError:
        raise HTTPException(409, "A device with this IP already exists in the site")
    await bump_site_config(db, d.site_id)
    await audit.record(db, "device.create", user=user, target_type="device", target_id=d.id,
                       detail=_audit_detail(body), request=request)
    return serialize.device(d)


@router.put("/{device_id}")
async def update_device(device_id: int, body: DeviceIn, request: Request, user: User = Depends(require_admin),
                        db: AsyncSession = Depends(get_db)):
    d = await db.get(Device, device_id)
    if not d:
        raise HTTPException(404, "Not found")
    old_site = d.site_id
    _apply(d, body)
    try:
        await db.flush()
    except IntegrityError:
        raise HTTPException(409, "A device with this IP already exists in the site")
    await bump_site_config(db, old_site, d.site_id)
    await audit.record(db, "device.update", user=user, target_type="device", target_id=d.id,
                       detail=_audit_detail(body), request=request)
    return serialize.device(d)


@router.delete("/{device_id}", status_code=204)
async def delete_device(device_id: int, request: Request, user: User = Depends(require_admin),
                        db: AsyncSession = Depends(get_db)):
    d = await db.get(Device, device_id)
    if not d:
        raise HTTPException(404, "Not found")
    await db.delete(d)
    await bump_site_config(db, d.site_id)
    await audit.record(db, "device.delete", user=user, target_type="device", target_id=device_id,
                       detail={"name": d.name, "ip": d.ip}, request=request)
