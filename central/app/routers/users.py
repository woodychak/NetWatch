from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit, serialize
from ..db import get_db
from ..models import AuditLog, Tenant, User
from ..schemas import UserIn
from ..security import hash_password, require_admin

router = APIRouter(prefix="/api", tags=["users"])


def _validate(body: UserIn) -> None:
    if body.role == "viewer" and not body.tenant_id:
        raise HTTPException(400, "Viewer users must belong to a tenant")
    if body.role == "admin":
        body.tenant_id = None


@router.get("/users")
async def list_users(_: User = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    return [serialize.user(u) for u in (await db.execute(select(User).order_by(User.email))).scalars()]


@router.post("/users", status_code=201)
async def create_user(body: UserIn, request: Request, admin: User = Depends(require_admin),
                      db: AsyncSession = Depends(get_db)):
    _validate(body)
    if not body.password:
        raise HTTPException(400, "Password required")
    if body.tenant_id and not await db.get(Tenant, body.tenant_id):
        raise HTTPException(400, "Unknown tenant")
    if (await db.execute(select(User).where(func.lower(User.email) == body.email.lower()))).first():
        raise HTTPException(409, "Email already exists")
    u = User(email=body.email.lower(), full_name=body.full_name, role=body.role, tenant_id=body.tenant_id,
             active=body.active, password_hash=hash_password(body.password))
    db.add(u)
    await db.flush()
    await audit.record(db, "user.create", user=admin, target_type="user", target_id=u.id,
                       detail={"email": u.email, "role": u.role, "tenant_id": u.tenant_id}, request=request)
    return serialize.user(u)


@router.put("/users/{user_id}")
async def update_user(user_id: int, body: UserIn, request: Request, admin: User = Depends(require_admin),
                      db: AsyncSession = Depends(get_db)):
    _validate(body)
    u = await db.get(User, user_id)
    if not u:
        raise HTTPException(404, "Not found")
    if u.id == admin.id and (body.role != "admin" or not body.active):
        raise HTTPException(400, "You cannot demote or deactivate yourself")
    u.email, u.full_name, u.role, u.tenant_id, u.active = (
        body.email.lower(), body.full_name, body.role, body.tenant_id, body.active)
    if body.password:
        u.password_hash = hash_password(body.password)
    await audit.record(db, "user.update", user=admin, target_type="user", target_id=u.id,
                       detail={"email": u.email, "role": u.role, "tenant_id": u.tenant_id,
                               "active": u.active, "password_changed": bool(body.password)}, request=request)
    return serialize.user(u)


@router.delete("/users/{user_id}", status_code=204)
async def delete_user(user_id: int, request: Request, admin: User = Depends(require_admin),
                      db: AsyncSession = Depends(get_db)):
    u = await db.get(User, user_id)
    if not u:
        raise HTTPException(404, "Not found")
    if u.id == admin.id:
        raise HTTPException(400, "You cannot delete yourself")
    await db.delete(u)
    await audit.record(db, "user.delete", user=admin, target_type="user", target_id=user_id,
                       detail={"email": u.email}, request=request)


@router.get("/audit")
async def list_audit(limit: int = 200, offset: int = 0, action: str | None = None,
                     _: User = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    q = select(AuditLog).order_by(AuditLog.ts.desc()).limit(min(limit, 1000)).offset(offset)
    if action:
        q = q.where(AuditLog.action.ilike(f"%{action}%"))
    return [
        {"id": a.id, "ts": a.ts, "user_email": a.user_email, "action": a.action, "target_type": a.target_type,
         "target_id": a.target_id, "detail": a.detail, "ip": a.ip}
        for a in (await db.execute(q)).scalars()
    ]
