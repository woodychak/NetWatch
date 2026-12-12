from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit, serialize
from ..alerting import engine
from ..db import get_db
from ..models import AlertEvent, AlertRecipient, AlertRule, Site, Tenant, User
from ..schemas import AlertRuleIn, RecipientIn
from ..security import current_user, ensure_tenant, require_admin, tenant_scope

router = APIRouter(prefix="/api", tags=["alerts"])


@router.get("/alert-rules")
async def list_rules(_: User = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    return [serialize.rule(r) for r in (await db.execute(select(AlertRule).order_by(AlertRule.id))).scalars()]


async def _push_keyword_rules(db: AsyncSession, *rules: tuple[str, int | None]) -> None:
    """Keyword rules are part of the collector config (local matching for local-only sites):
    bump config_version of every affected site. rules = (rule_type, tenant_id) before/after."""
    tenant_ids = {tid for rtype, tid in rules if rtype == "keyword"}
    if not any(rtype == "keyword" for rtype, _ in rules):
        return
    q = select(Site)
    if None not in tenant_ids:  # a global rule affects every site
        q = q.where(Site.tenant_id.in_(tenant_ids))
    for site in (await db.execute(q)).scalars():
        site.config_version += 1


def _check_rule(body: AlertRuleIn) -> None:
    if body.rule_type == "keyword" and not (body.keyword or "").strip():
        raise HTTPException(400, "Keyword rules need a keyword")


@router.post("/alert-rules", status_code=201)
async def create_rule(body: AlertRuleIn, request: Request, user: User = Depends(require_admin),
                      db: AsyncSession = Depends(get_db)):
    _check_rule(body)
    r = AlertRule(**body.model_dump())
    db.add(r)
    await db.flush()
    await _push_keyword_rules(db, (r.rule_type, r.tenant_id))
    await audit.record(db, "alert_rule.create", user=user, target_type="alert_rule", target_id=r.id,
                       detail=body.model_dump(), request=request)
    engine.invalidate()
    return serialize.rule(r)


@router.put("/alert-rules/{rule_id}")
async def update_rule(rule_id: int, body: AlertRuleIn, request: Request, user: User = Depends(require_admin),
                      db: AsyncSession = Depends(get_db)):
    _check_rule(body)
    r = await db.get(AlertRule, rule_id)
    if not r:
        raise HTTPException(404, "Not found")
    before = (r.rule_type, r.tenant_id)
    for k, v in body.model_dump().items():
        setattr(r, k, v)
    await _push_keyword_rules(db, before, (r.rule_type, r.tenant_id))
    await audit.record(db, "alert_rule.update", user=user, target_type="alert_rule", target_id=r.id,
                       detail=body.model_dump(), request=request)
    engine.invalidate()
    return serialize.rule(r)


@router.delete("/alert-rules/{rule_id}", status_code=204)
async def delete_rule(rule_id: int, request: Request, user: User = Depends(require_admin),
                      db: AsyncSession = Depends(get_db)):
    r = await db.get(AlertRule, rule_id)
    if not r:
        raise HTTPException(404, "Not found")
    await db.delete(r)
    for rec in (await db.execute(select(AlertRecipient).where(AlertRecipient.scope == "rule",
                                                             AlertRecipient.scope_id == rule_id))).scalars():
        await db.delete(rec)
    await _push_keyword_rules(db, (r.rule_type, r.tenant_id))
    await audit.record(db, "alert_rule.delete", user=user, target_type="alert_rule", target_id=rule_id,
                       detail={"name": r.name}, request=request)
    engine.invalidate()


@router.get("/recipients")
async def list_recipients(_: User = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(select(AlertRecipient).order_by(AlertRecipient.scope, AlertRecipient.scope_id,
                                                             AlertRecipient.email))).scalars().all()
    tenants = dict((await db.execute(select(Tenant.id, Tenant.name))).all())
    sites = dict((await db.execute(select(Site.id, Site.name))).all())
    rules = dict((await db.execute(select(AlertRule.id, AlertRule.name))).all())
    names = {"tenant": tenants, "site": sites, "rule": rules}
    return [{"id": r.id, "scope": r.scope, "scope_id": r.scope_id, "scope_name": names[r.scope].get(r.scope_id),
             "email": r.email} for r in rows]


@router.post("/recipients", status_code=201)
async def add_recipient(body: RecipientIn, request: Request, user: User = Depends(require_admin),
                        db: AsyncSession = Depends(get_db)):
    model = {"tenant": Tenant, "site": Site, "rule": AlertRule}[body.scope]
    if not await db.get(model, body.scope_id):
        raise HTTPException(400, f"Unknown {body.scope}")
    r = AlertRecipient(scope=body.scope, scope_id=body.scope_id, email=body.email.lower())
    db.add(r)
    try:
        await db.flush()
    except IntegrityError:
        raise HTTPException(409, "Recipient already exists for this scope")
    await audit.record(db, "recipient.create", user=user, target_type=body.scope, target_id=body.scope_id,
                       detail={"email": r.email}, request=request)
    return {"id": r.id, "scope": r.scope, "scope_id": r.scope_id, "email": r.email}


@router.delete("/recipients/{rid}", status_code=204)
async def delete_recipient(rid: int, request: Request, user: User = Depends(require_admin),
                           db: AsyncSession = Depends(get_db)):
    r = await db.get(AlertRecipient, rid)
    if not r:
        raise HTTPException(404, "Not found")
    await db.delete(r)
    await audit.record(db, "recipient.delete", user=user, target_type=r.scope, target_id=r.scope_id,
                       detail={"email": r.email}, request=request)


@router.get("/alerts")
async def list_alerts(limit: int = 100, unacked: bool = False, user: User = Depends(current_user),
                      db: AsyncSession = Depends(get_db)):
    q = select(AlertEvent).order_by(AlertEvent.created_at.desc()).limit(min(limit, 500))
    if (scope := tenant_scope(user)) is not None:
        q = q.where(AlertEvent.tenant_id == scope)
    if unacked:
        q = q.where(AlertEvent.acknowledged.is_(False))
    return [serialize.alert_event(e) for e in (await db.execute(q)).scalars()]


@router.post("/alerts/{event_id}/ack")
async def ack_alert(event_id: int, request: Request, user: User = Depends(require_admin),
                    db: AsyncSession = Depends(get_db)):
    e = await db.get(AlertEvent, event_id)
    if not e:
        raise HTTPException(404, "Not found")
    ensure_tenant(user, e.tenant_id)
    e.acknowledged, e.acknowledged_by = True, user.email
    await audit.record(db, "alert.ack", user=user, target_type="alert", target_id=e.id, request=request)
    return serialize.alert_event(e)
