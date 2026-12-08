"""Admin-facing agent management: enrolment tokens, list, revoke."""
import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit, pki, serialize
from ..db import get_db
from ..models import Agent, EnrollmentToken, Site, Tenant, User, utcnow
from ..realtime import hub
from ..schemas import TokenIn
from ..security import current_user, require_admin, tenant_scope

router = APIRouter(prefix="/api", tags=["agents"])


@router.get("/agents")
async def list_agents(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    q = (select(Agent, Site.name, Site.tenant_id, Tenant.name).join(Site, Agent.site_id == Site.id)
         .join(Tenant, Site.tenant_id == Tenant.id).order_by(Tenant.name, Site.name, Agent.name))
    if (scope := tenant_scope(user)) is not None:
        q = q.where(Site.tenant_id == scope)
    return [serialize.agent(a, sn, tid, tn) for a, sn, tid, tn in (await db.execute(q)).all()]


@router.post("/agents/{agent_id}/revoke")
async def revoke_agent(agent_id: int, request: Request, user: User = Depends(require_admin),
                       db: AsyncSession = Depends(get_db)):
    a = await db.get(Agent, agent_id)
    if not a:
        raise HTTPException(404, "Not found")
    a.status = "revoked"
    a.cert_fingerprint = None
    site = await db.get(Site, a.site_id)
    await audit.record(db, "agent.revoke", user=user, target_type="agent", target_id=a.id,
                       detail={"name": a.name}, request=request)
    hub.publish("agent", {"id": a.id, "site_id": a.site_id, "status": a.status}, tenant_id=site.tenant_id)
    return serialize.agent(a)


@router.delete("/agents/{agent_id}", status_code=204)
async def delete_agent(agent_id: int, request: Request, user: User = Depends(require_admin),
                       db: AsyncSession = Depends(get_db)):
    a = await db.get(Agent, agent_id)
    if not a:
        raise HTTPException(404, "Not found")
    await db.delete(a)
    await audit.record(db, "agent.delete", user=user, target_type="agent", target_id=agent_id,
                       detail={"name": a.name}, request=request)


@router.get("/enrollment-tokens")
async def list_tokens(_: User = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(select(EnrollmentToken, Site.name).join(Site, EnrollmentToken.site_id == Site.id)
                             .order_by(EnrollmentToken.created_at.desc()))).all()
    now = utcnow()
    return [{"id": t.id, "site_id": t.site_id, "site_name": sn, "token_prefix": t.token_prefix,
             "description": t.description, "expires_at": t.expires_at, "max_uses": t.max_uses, "uses": t.uses,
             "revoked": t.revoked, "created_by": t.created_by, "created_at": t.created_at,
             "valid": not t.revoked and t.expires_at > now and t.uses < t.max_uses} for t, sn in rows]


@router.post("/sites/{site_id}/enrollment-tokens", status_code=201)
async def create_token(site_id: int, body: TokenIn, request: Request, user: User = Depends(require_admin),
                       db: AsyncSession = Depends(get_db)):
    site = await db.get(Site, site_id)
    if not site:
        raise HTTPException(404, "Site not found")
    token = "nwe_" + secrets.token_urlsafe(24)
    t = EnrollmentToken(site_id=site.id, token_hash=pki.token_hash(token), token_prefix=token[:10],
                        description=body.description, max_uses=body.max_uses,
                        expires_at=utcnow() + timedelta(hours=body.ttl_hours), created_by=user.email)
    db.add(t)
    await db.flush()
    await audit.record(db, "enrollment_token.create", user=user, target_type="site", target_id=site.id,
                       detail={"token_prefix": t.token_prefix, "max_uses": t.max_uses,
                               "ttl_hours": body.ttl_hours}, request=request)
    # The plaintext token is only returned once.
    return {"id": t.id, "token": token, "expires_at": t.expires_at, "max_uses": t.max_uses, "site_id": site.id}


@router.delete("/enrollment-tokens/{token_id}", status_code=204)
async def revoke_token(token_id: int, request: Request, user: User = Depends(require_admin),
                       db: AsyncSession = Depends(get_db)):
    t = await db.get(EnrollmentToken, token_id)
    if not t:
        raise HTTPException(404, "Not found")
    t.revoked = True
    await audit.record(db, "enrollment_token.revoke", user=user, target_type="enrollment_token",
                       target_id=t.id, detail={"token_prefix": t.token_prefix}, request=request)
