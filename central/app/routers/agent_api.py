"""Collector-facing API. Served by nginx on :8443.

/agent/v1/enroll : server-auth TLS only (enrolment token in body)
/agent/v1/*      : mutual TLS. nginx verifies the client certificate against the internal CA and
                   forwards it (X-Client-Verify / X-Client-Cert); we map its fingerprint to an agent.
"""
import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit, ingest, pki
from ..crypto import decrypt
from ..db import get_db
from ..models import (Agent, AlertRule, Device, EnrollmentToken, Site, SiteHostMapping, Tenant, UrlMonitor,
                      utcnow)
from ..realtime import hub
from ..schemas import CollectorAlertsIn, DiscoveryResultIn, EnrollIn, HeartbeatIn, IngestIn, LocalLogResultIn

log = logging.getLogger("netwatch.agent_api")
router = APIRouter(prefix="/agent/v1", tags=["agent"])


async def current_agent(request: Request, db: AsyncSession = Depends(get_db)) -> Agent:
    if request.headers.get("x-client-verify") != "SUCCESS" or not request.headers.get("x-client-cert"):
        raise HTTPException(401, "Client certificate required")
    try:
        fp = pki.fingerprint_from_escaped_pem(request.headers["x-client-cert"])
    except Exception:
        raise HTTPException(401, "Bad client certificate")
    agent = (await db.execute(select(Agent).where(Agent.cert_fingerprint == fp))).scalar_one_or_none()
    if not agent:
        raise HTTPException(403, "Unknown agent certificate")
    if agent.status == "revoked":
        raise HTTPException(403, "Agent revoked")
    return agent


@router.post("/enroll")
async def enroll(body: EnrollIn, request: Request, db: AsyncSession = Depends(get_db)):
    tok = (await db.execute(select(EnrollmentToken).where(
        EnrollmentToken.token_hash == pki.token_hash(body.token)).with_for_update())).scalar_one_or_none()
    now = utcnow()
    if not tok or tok.revoked or tok.expires_at < now or tok.uses >= tok.max_uses:
        await audit.record(db, "agent.enroll_failed", user_email=f"agent:{body.name}",
                           detail={"reason": "invalid token"}, request=request)
        raise HTTPException(403, "Invalid, expired or used enrolment token")
    site = await db.get(Site, tok.site_id)
    # Re-enrolment of an agent with the same name in the same site replaces its certificate.
    agent = (await db.execute(select(Agent).where(Agent.site_id == site.id, Agent.name == body.name))).scalar_one_or_none()
    if agent is not None and agent.status == "revoked":
        raise HTTPException(403, "Agent with this name is revoked; delete it in the UI before re-enrolling")
    if agent is None:
        agent = Agent(site_id=site.id, name=body.name)
        db.add(agent)
        await db.flush()
    try:
        cert_pem, fp, serial, not_after = pki.sign_csr(body.csr_pem, agent.id)
    except Exception as exc:
        raise HTTPException(400, f"Bad CSR: {exc}")
    agent.cert_fingerprint, agent.cert_serial, agent.cert_expires_at = fp, serial, not_after
    agent.hostname, agent.version, agent.status, agent.enrolled_at = body.hostname, body.version, "offline", now
    tok.uses += 1
    await audit.record(db, "agent.enroll", user_email=f"agent:{body.name}", target_type="agent",
                       target_id=agent.id, detail={"site_id": site.id, "token_prefix": tok.token_prefix,
                                                   "fingerprint": fp}, request=request)
    log.info("agent %s enrolled for site %s", agent.id, site.name)
    return {"agent_id": agent.id, "site_id": site.id, "cert_pem": cert_pem, "ca_pem": pki.ca_pem()}


@router.post("/heartbeat")
async def heartbeat(body: HeartbeatIn, agent: Agent = Depends(current_agent), db: AsyncSession = Depends(get_db)):
    site = await db.get(Site, agent.site_id)
    was = agent.status
    agent.last_heartbeat = utcnow()
    agent.status = "online"
    agent.version, agent.hostname, agent.buffer_depth = body.version, body.hostname, body.buffer_depth
    agent.config_version_applied = body.config_version
    agent.info = {"uptime_seconds": body.uptime_seconds, **body.stats}
    await db.commit()
    if was != "online":
        log.info("agent %s online", agent.id)
    hub.publish("agent", {"id": agent.id, "site_id": site.id, "status": agent.status,
                          "buffer_depth": agent.buffer_depth, "last_heartbeat": agent.last_heartbeat,
                          "version": agent.version}, tenant_id=site.tenant_id)
    return {"config_version": site.config_version, "server_time": datetime.now().astimezone().isoformat()}


@router.get("/config")
async def config(agent: Agent = Depends(current_agent), db: AsyncSession = Depends(get_db)):
    """Remote configuration for the collector: what to poll / check."""
    site = await db.get(Site, agent.site_id)
    tenant = await db.get(Tenant, site.tenant_id)
    devices = (await db.execute(select(Device).where(Device.site_id == site.id))).scalars().all()
    from ..alerting import engine

    keyword_rules = await engine.rules(db, "keyword", site.tenant_id, cached=False)
    monitors = (await db.execute(select(UrlMonitor).where(UrlMonitor.site_id == site.id,
                                                          UrlMonitor.enabled.is_(True)))).scalars().all()
    host_maps = (await db.execute(select(SiteHostMapping).where(SiteHostMapping.site_id == site.id)
                                  .order_by(SiteHostMapping.hostname))).scalars().all()
    from .discovery import config_section
    from ..models import SiteDiscovery

    discovery_section = config_section(await db.get(SiteDiscovery, site.id))
    out_devices = []
    for d in devices:
        item = {"id": d.id, "name": d.name, "ip": d.ip, "vendor": d.vendor, "device_type": d.device_type}
        if d.poll_snmp:
            item["snmp"] = {"version": d.snmp_version, "port": d.snmp_port,
                            "community": decrypt(d.snmp_community_enc)}
            if d.snmp_version == "3" and d.snmp_v3:
                v3 = d.snmp_v3
                item["snmp"]["v3"] = {"username": v3.get("username"), "auth_protocol": v3.get("auth_protocol"),
                                      "priv_protocol": v3.get("priv_protocol"),
                                      "auth_key": decrypt(v3.get("auth_key_enc")),
                                      "priv_key": decrypt(v3.get("priv_key_enc"))}
        if d.poll_redfish and d.redfish_url:
            item["redfish"] = {"url": d.redfish_url, "username": d.redfish_username,
                               "password": decrypt(d.redfish_password_enc), "verify_tls": d.redfish_verify_tls}
        out_devices.append(item)
    return {
        "config_version": site.config_version,
        "agent_id": agent.id,
        "site": {"id": site.id, "name": site.name},
        # effective log mode: False = keep raw logs on the collector, only status + alerts go to central
        "upload_logs": site.effective_upload_logs(tenant),
        # enabled keyword rules for this site (global + tenant); matched locally when upload_logs is False
        "keyword_rules": [
            {"id": r.id, "name": r.name, "keyword": r.keyword, "max_severity": r.max_severity,
             "cooldown_seconds": r.cooldown_seconds}
            for r in keyword_rules if r.keyword
        ],
        # retention of the collector's local log store; null = the collector's own env default.
        # Older collectors ignore this key.
        "local_log_retention": {"days": site.local_log_retention_days, "max_rows": site.local_log_max_rows},
        # hostname -> IP overrides applied in-process for the collector's own checks (never /etc/hosts).
        # Older collectors ignore this key.
        "host_mappings": {"version": site.host_map_version or 0,
                          "entries": [{"hostname": m.hostname, "ip": m.ip} for m in host_maps]},
        # LAN discovery (subnets, schedule, "scan now" id, SNMP community). Older collectors ignore it.
        "discovery": discovery_section,
        "poll_interval_seconds": 30,
        "devices": out_devices,
        "url_monitors": [
            {"id": m.id, "name": m.name, "url": m.url, "interval_seconds": m.interval_seconds,
             "timeout_seconds": m.timeout_seconds, "expected_status": m.expected_status, "keyword": m.keyword,
             "verify_tls": m.verify_tls}
            for m in monitors
        ],
    }


@router.post("/ingest")
async def ingest_batch(body: IngestIn, agent: Agent = Depends(current_agent), db: AsyncSession = Depends(get_db)):
    site = await db.get(Site, agent.site_id)
    tenant = await db.get(Tenant, site.tenant_id)
    upload_logs = site.effective_upload_logs(tenant)
    out = {"accepted": await ingest.process(db, agent, site, body, upload_logs=upload_logs),
           "upload_logs": upload_logs, "config_version": site.config_version}
    if body.logs and not upload_logs:
        # Defence in depth: the collector should never send logs for a local-only site. If it does
        # (old collector, stale config, mode just changed) the raw logs are discarded, never stored.
        out["logs_dropped"] = len(body.logs)
        out["detail"] = (f"Site {site.name} is local-only (upload_logs=false): {len(body.logs)} raw log(s) "
                         "were discarded and not stored. Keep logs on the collector.")
    return out


@router.post("/alerts")
async def collector_alerts(body: CollectorAlertsIn, agent: Agent = Depends(current_agent),
                           db: AsyncSession = Depends(get_db)):
    """Keyword-rule matches evaluated on the collector (local-only sites). No raw log text is accepted."""
    from ..alerting import engine

    site = await db.get(Site, agent.site_id)
    result = await engine.on_collector_alerts(db, site, agent, body.alerts)
    await db.commit()
    return result


@router.get("/log-queries")
async def log_queries(wait: float = 25, agent: Agent = Depends(current_agent), db: AsyncSession = Depends(get_db)):
    """Long-poll for on-demand searches of this collector's local log store (local-only sites).

    Holds the request up to `wait` seconds (max 30) and returns as soon as a query is pending.
    """
    from ..remote_logs import broker

    agent_id, site_id = agent.id, agent.site_id
    await db.rollback()  # release the DB connection while we wait
    queries = await broker.wait_for_agent(site_id, agent_id, max(0.0, min(wait, 30.0)))
    return {"queries": queries}


@router.post("/log-queries/{query_id}/result")
async def log_query_result(query_id: str, body: LocalLogResultIn, agent: Agent = Depends(current_agent)):
    """Rows found on the collector. Held in memory only until the waiting UI request returns them."""
    from ..remote_logs import broker

    if not broker.submit(query_id, agent.id, body.model_dump()):
        raise HTTPException(410, "Query expired or unknown")
    return {"ok": True}


@router.post("/discovery/results")
async def discovery_results(body: DiscoveryResultIn, agent: Agent = Depends(current_agent),
                            db: AsyncSession = Depends(get_db)):
    """A finished LAN discovery scan from the site's collector."""
    from .discovery import process_results

    site = await db.get(Site, agent.site_id)
    return await process_results(db, site, agent, body)

