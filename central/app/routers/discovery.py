"""Network discovery: per-site settings, "Scan now", collector reports, and the discovered-devices list
that feeds the asset register. Admins edit; viewers read their own tenant. The SNMP community is
stored encrypted and is never returned, logged or written to audit values."""
import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit
from ..assets import snapshot
from ..crypto import decrypt, encrypt
from ..db import get_db
from ..hostmap import normalize_hostname
from ..models import Agent, Asset, DiscoveredDevice, Site, SiteDiscovery, Tenant, User, utcnow
from ..schemas import (DiscoveryBulkAddIn, DiscoveryLinkIn, DiscoveryResultIn, DiscoverySettingsIn,
                       DISCOVERY_MIN_PREFIX)
from ..security import current_user, ensure_tenant, require_admin, tenant_scope

log = logging.getLogger("netwatch.discovery")
router = APIRouter(prefix="/api", tags=["discovery"])

DEFAULT_PORTS = [22, 23, 80, 443, 445, 3389, 9100, 8443]
MASK = "••••••••"


# ------------------------------------------------------------------ settings
async def _settings(db: AsyncSession, site_id: int) -> SiteDiscovery | None:
    return await db.get(SiteDiscovery, site_id)


def settings_out(st: SiteDiscovery | None, site_id: int, admin: bool) -> dict:
    st = st or SiteDiscovery(site_id=site_id, enabled=False, subnets=[], interval_minutes=1440, ports=[],
                             auto_update_assets=False)
    pending = bool(st.scan_requested_at and (st.last_scan_at is None or st.last_scan_at < st.scan_requested_at))
    out = {"site_id": site_id, "enabled": bool(st.enabled), "subnets": st.subnets or [],
           "interval_minutes": st.interval_minutes if st.interval_minutes is not None else 1440,
           "ports": st.ports or [], "default_ports": DEFAULT_PORTS, "max_prefix": DISCOVERY_MIN_PREFIX,
           "auto_update_assets": bool(st.auto_update_assets),
           "snmp_community_set": bool(st.snmp_community_enc),
           "scan_requested_at": st.scan_requested_at, "scan_pending": pending,
           "last_scan_at": st.last_scan_at, "last_scan": st.last_scan}
    if admin:  # admins see that a community is set, masked; never the value
        out["snmp_community_masked"] = MASK if st.snmp_community_enc else None
    return out


def config_section(st: SiteDiscovery | None) -> dict:
    """Section of /agent/v1/config. The community is decrypted only here, for the mTLS-authenticated collector."""
    if st is None or not st.enabled:
        return {"enabled": False}
    return {"enabled": True, "subnets": st.subnets or [], "interval_minutes": st.interval_minutes or 0,
            "ports": st.ports or [], "snmp_community": decrypt(st.snmp_community_enc),
            "scan_request_id": st.scan_request_id}


async def _site_checked(db: AsyncSession, user: User, site_id: int) -> Site:
    s = await db.get(Site, site_id)
    if s is None:
        raise HTTPException(404, "Not found")
    ensure_tenant(user, s.tenant_id)
    return s


@router.get("/sites/{site_id}/discovery")
async def get_settings(site_id: int, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    await _site_checked(db, user, site_id)
    return settings_out(await _settings(db, site_id), site_id, user.role == "admin")


def _public(st: SiteDiscovery) -> dict:
    return {"enabled": st.enabled, "subnets": st.subnets, "interval_minutes": st.interval_minutes,
            "ports": st.ports, "auto_update_assets": st.auto_update_assets}


@router.put("/sites/{site_id}/discovery")
async def put_settings(site_id: int, body: DiscoverySettingsIn, request: Request, user: User = Depends(require_admin),
                       db: AsyncSession = Depends(get_db)):
    site = await _site_checked(db, user, site_id)
    st = await _settings(db, site_id)
    if st is None:
        st = SiteDiscovery(site_id=site_id, enabled=False, subnets=[], interval_minutes=1440, ports=[],
                           auto_update_assets=False)
        db.add(st)
    old = _public(st)
    st.enabled, st.subnets, st.interval_minutes = body.enabled, body.subnets, body.interval_minutes
    st.ports, st.auto_update_assets = body.ports, body.auto_update_assets
    community = None  # audit only says what happened to it, never the value
    if body.snmp_community is not None:
        if body.snmp_community == "" and st.snmp_community_enc:
            st.snmp_community_enc, community = None, "cleared"
        elif body.snmp_community and decrypt(st.snmp_community_enc) != body.snmp_community:
            st.snmp_community_enc, community = encrypt(body.snmp_community), "replaced"
    new = _public(st)
    changes = {k: {"old": old[k], "new": new[k]} for k in new if old[k] != new[k]}
    if community:
        changes["snmp_community"] = community
    if changes:
        site.config_version += 1  # delivered with the collector's next config pull
        await audit.record(db, "site.discovery.update", user=user, target_type="site", target_id=site_id,
                           detail={"site": site.name, "changes": changes}, request=request)
    else:
        await db.commit()
    return settings_out(await _settings(db, site_id), site_id, True)


@router.post("/sites/{site_id}/discovery/scan")
async def scan_now(site_id: int, request: Request, user: User = Depends(require_admin),
                   db: AsyncSession = Depends(get_db)):
    """Ask the site's collector to scan now: a new scan_request_id travels in the config pull (≈15 s)."""
    site = await _site_checked(db, user, site_id)
    st = await _settings(db, site_id)
    if st is None or not st.enabled or not st.subnets:
        raise HTTPException(400, "Enable discovery and configure at least one subnet first")
    st.scan_request_id, st.scan_requested_at = uuid.uuid4().hex, utcnow()
    site.config_version += 1
    await audit.record(db, "site.discovery.scan", user=user, target_type="site", target_id=site_id,
                       detail={"site": site.name, "subnets": st.subnets}, request=request)
    return settings_out(st, site_id, True)


# ------------------------------------------------------------------ collector report
def _norm_host(h: str | None) -> str:
    try:
        return normalize_hostname(h) if h else ""
    except ValueError:
        return ""


def _suggest(asset: Asset, rec: DiscoveredDevice) -> dict:
    changes = {}
    if rec.ip and asset.ip != rec.ip:
        changes["ip"] = {"old": asset.ip, "new": rec.ip}
    host = _norm_host(rec.hostname)
    if host and asset.hostname != host:
        changes["hostname"] = {"old": asset.hostname, "new": host}
    if rec.mac and not asset.mac:
        changes["mac"] = {"old": asset.mac, "new": rec.mac}
    return changes


async def _apply(db: AsyncSession, asset: Asset, changes: dict, by: str, user: User | None = None,
                 request: Request | None = None) -> None:
    old = snapshot(asset)
    for k, v in changes.items():
        setattr(asset, k, v["new"])
    await audit.record(db, "asset.update", user=user, user_email=None if user else by, target_type="asset",
                       target_id=asset.id, commit=False, request=request,
                       detail={"tenant_id": asset.tenant_id, "asset_tag": asset.asset_tag, "source": "discovery",
                               "changes": {k: {"old": old[k], "new": snapshot(asset)[k]} for k in changes}})


async def process_results(db: AsyncSession, site: Site, agent: Agent, body: DiscoveryResultIn) -> dict:
    now = utcnow()
    st = await _settings(db, site.id)
    recs = list((await db.execute(select(DiscoveredDevice).where(DiscoveredDevice.tenant_id == site.tenant_id)))
                .scalars())
    by_mac = {r.mac: r for r in recs if r.mac}
    by_ip = {r.ip: r for r in recs if r.site_id == site.id}
    assets = list((await db.execute(select(Asset).where(Asset.tenant_id == site.tenant_id))).scalars())
    assets_by_id = {a.id: a for a in assets}
    assets_by_mac = {a.mac: a for a in assets if a.mac}
    assets_by_ip = {a.ip: a for a in assets if a.ip and not a.mac and a.site_id in (site.id, None)}
    by = f"discovery:{agent.name}"
    new = matched = applied = suggested = 0
    for dev in body.devices:
        rec = by_mac.get(dev.mac) if dev.mac else None
        if rec is None:  # fall back to site + IP (routed subnets give no MAC)
            rec = by_ip.get(dev.ip)
            if rec is not None and rec.mac and dev.mac and rec.mac != dev.mac:
                rec = None  # the IP now belongs to a different device
        if rec is None:
            rec = DiscoveredDevice(tenant_id=site.tenant_id, site_id=site.id, ip=dev.ip, first_seen=now,
                                   status="pending")
            db.add(rec)
            new += 1
        if by_ip.get(rec.ip) is rec:
            by_ip.pop(rec.ip)
        rec.site_id, rec.ip, rec.last_seen = site.id, dev.ip, now
        rec.mac = dev.mac or rec.mac
        if dev.mac:
            by_mac[dev.mac] = rec
        by_ip[dev.ip] = rec
        rec.hostname = (dev.hostname or rec.hostname or "")[:253]
        rec.vendor = (dev.vendor or "")[:200]
        rec.guessed_type, rec.guess_reason = dev.guessed_type, dev.guess_reason
        rec.snmp, rec.open_ports, rec.alive_via = dev.snmp, dev.open_ports, dev.alive_via

        asset = assets_by_id.get(rec.asset_id) if rec.asset_id else None
        if asset is None and rec.status != "ignored":
            asset = (assets_by_mac.get(rec.mac) if rec.mac else None) or assets_by_ip.get(rec.ip)
            if asset is not None:
                rec.asset_id, rec.status = asset.id, "added"
                matched += 1
        if asset is None:
            continue
        asset.last_seen = now
        changes = _suggest(asset, rec)
        if not changes:
            rec.suggestion = None
        elif st is not None and st.auto_update_assets:
            await _apply(db, asset, changes, by)
            rec.suggestion = None
            applied += 1
        elif rec.suggestion != changes:
            rec.suggestion = changes
            suggested += 1
            await audit.record(db, "discovery.suggest", user_email=by, target_type="asset", target_id=asset.id,
                               commit=False, detail={"tenant_id": asset.tenant_id, "asset_tag": asset.asset_tag,
                                                     "changes": changes})
    summary = {"at": now.isoformat(), "agent": agent.name, "reason": body.reason, "hosts_scanned": body.hosts_scanned,
               "found": len(body.devices), "new": new, "matched_assets": matched, "applied": applied,
               "suggested": suggested, "duration_s": body.duration_s, "icmp": body.icmp, "errors": body.errors[:20],
               "with_mac": sum(1 for d in body.devices if d.mac)}
    if st is not None:
        st.last_scan_at, st.last_scan = now, summary
    await audit.record(db, "discovery.scan", user_email=by, target_type="site", target_id=site.id, commit=False,
                       detail={k: v for k, v in summary.items() if k != "at"})
    await db.commit()
    log.info("discovery report site=%s agent=%s found=%d new=%d matched=%d", site.id, agent.name,
             len(body.devices), new, matched)
    return {"ok": True, **{k: summary[k] for k in ("found", "new", "matched_assets", "applied", "suggested")}}


# ------------------------------------------------------------------ discovered devices
def device_out(r: DiscoveredDevice, site_name: str | None, tenant_name: str | None, asset: Asset | None) -> dict:
    return {"id": r.id, "tenant_id": r.tenant_id, "tenant_name": tenant_name, "site_id": r.site_id,
            "site_name": site_name, "ip": r.ip, "mac": r.mac, "hostname": r.hostname, "vendor": r.vendor,
            "guessed_type": r.guessed_type, "guess_reason": r.guess_reason, "snmp": r.snmp,
            "open_ports": r.open_ports or [], "alive_via": r.alive_via, "first_seen": r.first_seen,
            "last_seen": r.last_seen, "status": r.status, "asset_id": r.asset_id,
            "asset_tag": asset.asset_tag if asset else None, "asset_name": asset.name if asset else None,
            "suggestion": r.suggestion}


def _dev_query():
    return (select(DiscoveredDevice, Site.name, Tenant.name, Asset)
            .join(Site, DiscoveredDevice.site_id == Site.id)
            .join(Tenant, DiscoveredDevice.tenant_id == Tenant.id)
            .outerjoin(Asset, DiscoveredDevice.asset_id == Asset.id))


@router.get("/discovery")
async def list_discovered(q: str = "", tenant_id: int | None = None, site_id: int | None = None,
                          status: str = Query("", pattern="^(|pending|ignored|added)$"), type: str = "",
                          limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0),
                          user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    query = _dev_query()
    if (scope := tenant_scope(user)) is not None:
        query = query.where(DiscoveredDevice.tenant_id == scope)
    if tenant_id:
        query = query.where(DiscoveredDevice.tenant_id == tenant_id)
    if site_id:
        query = query.where(DiscoveredDevice.site_id == site_id)
    base = query
    if status:
        query = query.where(DiscoveredDevice.status == status)
    if type:
        query = query.where(DiscoveredDevice.guessed_type == type)
    for term in q.split()[:8]:
        like = f"%{term.lower()}%"
        query = query.where(or_(*(func.lower(c).like(like) for c in (
            DiscoveredDevice.ip, DiscoveredDevice.mac, DiscoveredDevice.hostname, DiscoveredDevice.vendor))))
    total = (await db.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
    sub = base.subquery()
    counts = dict((await db.execute(select(sub.c.status, func.count()).group_by(sub.c.status))).all())
    rows = (await db.execute(query.order_by(DiscoveredDevice.site_id, DiscoveredDevice.status,
                                            DiscoveredDevice.ip).limit(limit).offset(offset))).all()
    return {"total": total, "counts": {s: counts.get(s, 0) for s in ("pending", "ignored", "added")},
            "items": [device_out(*r) for r in rows]}


async def _rec(db: AsyncSession, user: User, rec_id: int) -> DiscoveredDevice:
    r = await db.get(DiscoveredDevice, rec_id)
    if r is None:
        raise HTTPException(404, "Not found")
    ensure_tenant(user, r.tenant_id)
    return r


async def _one(db: AsyncSession, rec_id: int) -> dict:
    return device_out(*(await db.execute(_dev_query().where(DiscoveredDevice.id == rec_id))).one())


@router.post("/discovery/{rec_id}/ignore")
async def ignore(rec_id: int, request: Request, user: User = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    r = await _rec(db, user, rec_id)
    old = r.status
    r.status = "ignored"
    await audit.record(db, "discovery.ignore", user=user, target_type="discovered_device", target_id=r.id,
                       detail={"ip": r.ip, "mac": r.mac, "old": old, "new": "ignored"}, request=request)
    return await _one(db, rec_id)


@router.post("/discovery/{rec_id}/restore")
async def restore(rec_id: int, request: Request, user: User = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    r = await _rec(db, user, rec_id)
    old = r.status
    r.status = "added" if r.asset_id else "pending"
    await audit.record(db, "discovery.restore", user=user, target_type="discovered_device", target_id=r.id,
                       detail={"ip": r.ip, "mac": r.mac, "old": old, "new": r.status}, request=request)
    return await _one(db, rec_id)


@router.post("/discovery/{rec_id}/link")
async def link(rec_id: int, body: DiscoveryLinkIn, request: Request, user: User = Depends(require_admin),
               db: AsyncSession = Depends(get_db)):
    """Link to an existing asset (also used right after "Add to assets"). Differences become a suggestion."""
    r = await _rec(db, user, rec_id)
    a = await db.get(Asset, body.asset_id)
    if a is None or a.tenant_id != r.tenant_id:
        raise HTTPException(400, "Asset not found in this tenant")
    old = {"status": r.status, "asset_id": r.asset_id}
    r.asset_id, r.status = a.id, "added"
    a.last_seen = r.last_seen
    r.suggestion = _suggest(a, r) or None
    await audit.record(db, "discovery.link", user=user, target_type="discovered_device", target_id=r.id,
                       detail={"ip": r.ip, "mac": r.mac, "asset_tag": a.asset_tag, "old": old,
                               "new": {"status": "added", "asset_id": a.id}}, request=request)
    return await _one(db, rec_id)


@router.post("/discovery/{rec_id}/apply")
async def apply_suggestion(rec_id: int, request: Request, user: User = Depends(require_admin),
                           db: AsyncSession = Depends(get_db)):
    """Apply the suggested IP / hostname / MAC changes to the linked asset."""
    r = await _rec(db, user, rec_id)
    a = await db.get(Asset, r.asset_id) if r.asset_id else None
    if a is None:
        raise HTTPException(400, "Not linked to an asset")
    changes = _suggest(a, r)
    if changes:
        await _apply(db, a, changes, "", user=user, request=request)
    r.suggestion = None
    await db.commit()
    return await _one(db, rec_id)


async def _next_tags(db: AsyncSession, tenant_id: int, prefix: str, n: int) -> list[str]:
    taken = {t.lower() for t in (await db.execute(select(Asset.asset_tag).where(Asset.tenant_id == tenant_id))).scalars()}
    out, i = [], 1
    while len(out) < n:
        tag = f"{prefix}{i:04d}"
        if tag.lower() not in taken:
            out.append(tag)
        i += 1
    return out


@router.post("/discovery/bulk-add")
async def bulk_add(body: DiscoveryBulkAddIn, request: Request, user: User = Depends(require_admin),
                   db: AsyncSession = Depends(get_db)):
    """Create one asset per selected discovered device (pending ones only), prefilled from discovery."""
    recs = list((await db.execute(select(DiscoveredDevice).where(DiscoveredDevice.id.in_(body.ids)))).scalars())
    if len(recs) != len(set(body.ids)):
        raise HTTPException(404, "Some discovered devices were not found")
    created, skipped = [], []
    by_tenant: dict[int, list[DiscoveredDevice]] = {}
    for r in recs:
        if r.status != "pending":
            skipped.append(r.id)
        else:
            by_tenant.setdefault(r.tenant_id, []).append(r)
    for tenant_id, items in by_tenant.items():
        tags = await _next_tags(db, tenant_id, body.tag_prefix, len(items))
        for r, tag in zip(sorted(items, key=lambda x: x.ip), tags):
            snmp = r.snmp or {}
            a = Asset(tenant_id=tenant_id, site_id=r.site_id, asset_tag=tag,
                      name=(_norm_host(r.hostname) or snmp.get("sys_name") or r.ip)[:200],
                      asset_type=r.guessed_type, brand="" if (r.vendor or "").startswith("(") else (r.vendor or "")[:100],
                      model=(snmp.get("model") or "")[:120], serial_number=(snmp.get("serial") or "")[:120],
                      ip=r.ip, mac=r.mac or "", hostname=_norm_host(r.hostname), status="in_use",
                      notes="Added from network discovery", last_seen=r.last_seen)
            db.add(a)
            await db.flush()
            r.asset_id, r.status, r.suggestion = a.id, "added", None
            await audit.record(db, "asset.create", user=user, target_type="asset", target_id=a.id, commit=False,
                               request=request, detail={"tenant_id": tenant_id, "asset_tag": tag, "source": "discovery",
                                                        "old": None, "new": snapshot(a)})
            created.append({"discovered_id": r.id, "asset_id": a.id, "asset_tag": tag})
    await db.commit()
    return {"created": created, "skipped": skipped}


@router.delete("/discovery/{rec_id}", status_code=204)
async def forget(rec_id: int, request: Request, user: User = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    r = await _rec(db, user, rec_id)
    detail = {"ip": r.ip, "mac": r.mac, "site_id": r.site_id, "status": r.status}
    await db.delete(r)
    await audit.record(db, "discovery.delete", user=user, target_type="discovered_device", target_id=rec_id,
                       detail=detail, request=request)
    return Response(status_code=204)


@router.delete("/sites/{site_id}/discovery/devices")
async def clear_site(site_id: int, request: Request, user: User = Depends(require_admin),
                     db: AsyncSession = Depends(get_db)):
    """Forget everything discovered at a site (assets are not touched)."""
    site = await _site_checked(db, user, site_id)
    n = (await db.execute(delete(DiscoveredDevice).where(DiscoveredDevice.site_id == site_id))).rowcount
    await audit.record(db, "discovery.clear", user=user, target_type="site", target_id=site_id,
                       detail={"site": site.name, "removed": n}, request=request)
    return {"removed": n}

