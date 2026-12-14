"""Per-site host mappings (hostname -> IP) applied in-process by the site's collector.

Admins create / update / delete / import; viewers can read their own tenant's sites. Every change bumps
the site's host_map_version and config_version (the collector picks it up with its next config pull)
and is audited with old and new values.
"""
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit
from ..serialize import reported_hosts
from ..db import get_db
from ..hostmap import MAX_ENTRIES, parse_hosts_file
from ..models import Agent, Site, SiteHostMapping, User
from ..schemas import HostImportIn, HostMappingIn
from ..security import current_user, ensure_tenant, require_admin

router = APIRouter(prefix="/api/sites", tags=["host-mappings"])


def entry_out(m: SiteHostMapping) -> dict:
    return {"id": m.id, "hostname": m.hostname, "ip": m.ip, "note": m.note,
            "created_at": m.created_at, "updated_at": m.updated_at}


def _val(m: SiteHostMapping | None) -> dict | None:
    return None if m is None else {"ip": m.ip, "note": m.note}


async def _site(db: AsyncSession, site_id: int, user: User) -> Site:
    s = await db.get(Site, site_id)
    if s is None:
        raise HTTPException(404, "Not found")
    ensure_tenant(user, s.tenant_id)
    return s


async def _entries(db: AsyncSession, site_id: int) -> list[SiteHostMapping]:
    return list((await db.execute(select(SiteHostMapping).where(SiteHostMapping.site_id == site_id)
                                  .order_by(SiteHostMapping.hostname))).scalars())


async def _count(db: AsyncSession, site_id: int) -> int:
    return (await db.execute(select(func.count()).select_from(SiteHostMapping)
                             .where(SiteHostMapping.site_id == site_id))).scalar_one()


def _bump(s: Site) -> None:
    s.host_map_version = (s.host_map_version or 0) + 1
    s.config_version += 1  # delivered with the collector's next config pull (≈15 s)


@router.get("/{site_id}/hosts")
async def list_hosts(site_id: int, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    s = await _site(db, site_id, user)
    entries = await _entries(db, site_id)
    agents = list((await db.execute(select(Agent).where(Agent.site_id == site_id).order_by(Agent.name))).scalars())
    return {"site_id": s.id, "version": s.host_map_version or 0, "count": len(entries), "max_entries": MAX_ENTRIES,
            "entries": [entry_out(m) for m in entries], "reported": reported_hosts(agents, s.host_map_version or 0)}


async def _dup(db: AsyncSession, site_id: int, hostname: str, exclude_id: int | None = None) -> None:
    q = select(SiteHostMapping.id).where(SiteHostMapping.site_id == site_id, SiteHostMapping.hostname == hostname)
    if exclude_id is not None:
        q = q.where(SiteHostMapping.id != exclude_id)
    if (await db.execute(q)).first():
        raise HTTPException(409, f"Hostname {hostname} is already mapped for this site")


@router.post("/{site_id}/hosts", status_code=201)
async def create_host(site_id: int, body: HostMappingIn, request: Request, user: User = Depends(require_admin),
                      db: AsyncSession = Depends(get_db)):
    s = await _site(db, site_id, user)
    await _dup(db, site_id, body.hostname)
    if await _count(db, site_id) >= MAX_ENTRIES:
        raise HTTPException(400, f"A site can have at most {MAX_ENTRIES} host mappings")
    m = SiteHostMapping(site_id=site_id, **body.model_dump())
    db.add(m)
    _bump(s)
    await db.flush()
    await audit.record(db, "site.hosts.create", user=user, target_type="site", target_id=site_id,
                       detail={"site": s.name, "hostname": m.hostname, "old": None, "new": _val(m),
                               "host_map_version": s.host_map_version}, request=request)
    return entry_out(m)


async def _get_entry(db: AsyncSession, site_id: int, host_id: int) -> SiteHostMapping:
    m = await db.get(SiteHostMapping, host_id)
    if m is None or m.site_id != site_id:
        raise HTTPException(404, "Not found")
    return m


@router.put("/{site_id}/hosts/{host_id}")
async def update_host(site_id: int, host_id: int, body: HostMappingIn, request: Request,
                      user: User = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    s = await _site(db, site_id, user)
    m = await _get_entry(db, site_id, host_id)
    await _dup(db, site_id, body.hostname, exclude_id=host_id)
    old = {"hostname": m.hostname, **_val(m)}
    new = body.model_dump()
    if old == new:
        return entry_out(m)
    m.hostname, m.ip, m.note = body.hostname, body.ip, body.note
    _bump(s)
    await audit.record(db, "site.hosts.update", user=user, target_type="site", target_id=site_id,
                       detail={"site": s.name, "id": host_id, "old": old, "new": new,
                               "host_map_version": s.host_map_version}, request=request)
    return entry_out(m)


@router.delete("/{site_id}/hosts/{host_id}", status_code=204)
async def delete_host(site_id: int, host_id: int, request: Request, user: User = Depends(require_admin),
                      db: AsyncSession = Depends(get_db)):
    s = await _site(db, site_id, user)
    m = await _get_entry(db, site_id, host_id)
    old = {"hostname": m.hostname, **_val(m)}
    await db.delete(m)
    _bump(s)
    await audit.record(db, "site.hosts.delete", user=user, target_type="site", target_id=site_id,
                       detail={"site": s.name, "hostname": old["hostname"], "old": old, "new": None,
                               "host_map_version": s.host_map_version}, request=request)
    return Response(status_code=204)


@router.post("/{site_id}/hosts/import")
async def import_hosts(site_id: int, body: HostImportIn, request: Request, user: User = Depends(require_admin),
                       db: AsyncSession = Depends(get_db)):
    """Bulk import from a pasted hosts file (or parsed entries). dry_run=true returns the preview only."""
    s = await _site(db, site_id, user)
    if body.text is not None:
        incoming, problems = parse_hosts_file(body.text)
    else:
        incoming, problems, seen = [], [], set()
        for e in body.entries or []:
            if e.hostname in seen:
                problems.append({"line": None, "text": e.hostname, "error": f"duplicate hostname {e.hostname}"})
                continue
            seen.add(e.hostname)
            incoming.append(e.model_dump())
    current = {m.hostname: m for m in await _entries(db, site_id)}
    added, updated, unchanged = [], [], []
    for e in incoming:
        m = current.get(e["hostname"])
        if m is None:
            added.append(e)
        elif (m.ip, m.note) != (e["ip"], e["note"]):
            updated.append({**e, "old": _val(m)})
        else:
            unchanged.append(e["hostname"])
    names = {e["hostname"] for e in incoming}
    removed = [h for h in current if h not in names] if body.mode == "replace" else []
    total_after = len(current) + len(added) - len(removed)
    result = {"mode": body.mode, "dry_run": body.dry_run, "parsed": len(incoming), "added": added,
              "updated": updated, "unchanged": unchanged, "removed": removed, "problems": problems,
              "total_after": total_after, "max_entries": MAX_ENTRIES}
    if total_after > MAX_ENTRIES:
        raise HTTPException(400, f"Import would leave {total_after} host mappings; a site can have at most "
                                 f"{MAX_ENTRIES}")
    if body.dry_run or not (added or updated or removed):
        result["version"] = s.host_map_version or 0
        return result
    for e in added:
        db.add(SiteHostMapping(site_id=site_id, **e))
    for e in updated:
        m = current[e["hostname"]]
        m.ip, m.note = e["ip"], e["note"]
    for h in removed:
        await db.delete(current[h])
    _bump(s)
    changes = ([{"hostname": e["hostname"], "old": None, "new": {"ip": e["ip"], "note": e["note"]}} for e in added]
               + [{"hostname": e["hostname"], "old": e["old"], "new": {"ip": e["ip"], "note": e["note"]}}
                  for e in updated]
               + [{"hostname": h, "old": _val(current[h]), "new": None} for h in removed])
    await audit.record(db, "site.hosts.import", user=user, target_type="site", target_id=site_id,
                       detail={"site": s.name, "mode": body.mode, "changes": changes,
                               "problems": len(problems), "host_map_version": s.host_map_version},
                       request=request)
    result["version"] = s.host_map_version
    return result
