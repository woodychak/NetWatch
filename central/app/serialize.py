"""Model -> JSON dicts. Secrets are never returned."""
from .models import Agent, AlertEvent, AlertRule, Device, Site, Tenant, UrlMonitor, User


def tenant(t: Tenant) -> dict:
    return {"id": t.id, "name": t.name, "retention_days": t.retention_days, "upload_logs": t.upload_logs,
            "created_at": t.created_at}


def reported_hosts(agents, version: int) -> list[dict]:
    """What each collector last reported in its heartbeat. applied=None: collector older than 0.4.0."""
    out = []
    for a in agents:
        info = a.info or {}
        v = info.get("host_map_version")
        out.append({"agent_id": a.id, "agent_name": a.name, "status": a.status, "version": a.version,
                    "last_heartbeat": a.last_heartbeat, "host_map_version": v,
                    "host_map_count": info.get("host_map_count"),
                    "applied": None if v is None else v == version})
    return out


def reported_retention(agents) -> list[dict]:
    """Local-log retention the site's collectors last reported in their heartbeat (None = older collector)."""
    out = []
    for a in agents:
        info = a.info or {}
        out.append({"agent_id": a.id, "agent_name": a.name, "status": a.status, "version": a.version,
                    "last_heartbeat": a.last_heartbeat,
                    "retention_days": info.get("local_log_retention_days"),
                    "max_rows": info.get("local_log_max_rows"),
                    "source": info.get("local_log_retention_source")})  # "central" | "default"
    return out


def site(s: Site, t: Tenant, agents=None, host_count: int | None = None) -> dict:
    return {
        "id": s.id, "tenant_id": s.tenant_id, "tenant_name": t.name, "name": s.name,
        "location": s.location, "config_version": s.config_version, "created_at": s.created_at,
        "upload_logs": s.upload_logs,  # null = inherit
        "tenant_upload_logs": t.upload_logs,
        "effective_upload_logs": s.effective_upload_logs(t),
        "local_log_retention_days": s.local_log_retention_days,  # null = collector default
        "local_log_max_rows": s.local_log_max_rows,
        "local_log_retention_reported": reported_retention(agents or []),
        "host_map_version": s.host_map_version or 0,
        "host_map_count": host_count,
        "host_map_reported": reported_hosts(agents or [], s.host_map_version or 0),
    }


def device(d: Device, site_name: str | None = None, tenant_id: int | None = None,
           tenant_name: str | None = None) -> dict:
    return {
        "id": d.id, "site_id": d.site_id, "site_name": site_name, "tenant_id": tenant_id,
        "tenant_name": tenant_name, "name": d.name, "ip": d.ip, "vendor": d.vendor,
        "device_type": d.device_type, "model": d.model,
        "poll_snmp": d.poll_snmp, "snmp_version": d.snmp_version, "snmp_port": d.snmp_port,
        "snmp_community_set": bool(d.snmp_community_enc),
        "snmp_v3_username": (d.snmp_v3 or {}).get("username"),
        "snmp_v3_auth_protocol": (d.snmp_v3 or {}).get("auth_protocol"),
        "snmp_v3_priv_protocol": (d.snmp_v3 or {}).get("priv_protocol"),
        "snmp_v3_auth_key_set": bool((d.snmp_v3 or {}).get("auth_key_enc")),
        "snmp_v3_priv_key_set": bool((d.snmp_v3 or {}).get("priv_key_enc")),
        "poll_redfish": d.poll_redfish, "redfish_url": d.redfish_url,
        "redfish_username": d.redfish_username, "redfish_password_set": bool(d.redfish_password_enc),
        "redfish_verify_tls": d.redfish_verify_tls,
        "status": d.status, "status_reason": d.status_reason, "status_changed_at": d.status_changed_at,
        "last_seen": d.last_seen, "last_poll": d.last_poll,
        "metrics": {k: v for k, v in (d.metrics or {}).items() if k != "_owners"},
        "component_faults": component_faults(d),
    }


def component_faults(d: Device) -> list[dict]:
    """Open hardware faults, one row per component even when SNMP and Redfish both report it, worst first."""
    rank = {"Warning": 2, "Critical": 3}
    out: dict[str, dict] = {}
    for source, st in sorted((d.component_state or {}).items()):
        for key, f in ((st or {}).get("faults") or {}).items():
            row = out.get(key)
            if row is None:
                out[key] = {"key": key, "source": source, "label": f.get("label"), "health": f.get("health"),
                            "detail": f.get("detail"), "since": f.get("since")}
                continue
            row["source"] += f" + {source}"
            if rank.get(f.get("health"), 0) > rank.get(row["health"], 0):
                row["health"], row["detail"] = f.get("health"), f.get("detail") or row["detail"]
            elif f.get("detail") and (row["detail"] or "").lower() in ("", "enabled"):
                row["detail"] = f["detail"]  # Redfish State "Enabled" says less than SNMP's "failed"
            if f.get("since") and (not row["since"] or f["since"] < row["since"]):
                row["since"] = f["since"]
    return sorted(out.values(), key=lambda f: (f["health"] != "Critical", f["label"] or ""))


def agent(a: Agent, site_name: str | None = None, tenant_id: int | None = None,
          tenant_name: str | None = None, upload_logs: bool | None = None) -> dict:
    return {
        "effective_upload_logs": upload_logs,
        "id": a.id, "site_id": a.site_id, "site_name": site_name, "tenant_id": tenant_id,
        "tenant_name": tenant_name, "name": a.name, "hostname": a.hostname, "version": a.version,
        "status": a.status, "last_heartbeat": a.last_heartbeat, "buffer_depth": a.buffer_depth,
        "cert_fingerprint": a.cert_fingerprint, "cert_expires_at": a.cert_expires_at,
        "config_version_applied": a.config_version_applied, "enrolled_at": a.enrolled_at,
        "info": a.info or {},
    }


def user(u: User) -> dict:
    return {
        "id": u.id, "email": u.email, "full_name": u.full_name, "role": u.role,
        "tenant_id": u.tenant_id, "active": u.active, "last_login": u.last_login,
        "created_at": u.created_at,
    }


def rule(r: AlertRule) -> dict:
    return {
        "id": r.id, "tenant_id": r.tenant_id, "name": r.name, "rule_type": r.rule_type,
        "keyword": r.keyword, "max_severity": r.max_severity, "severity": r.severity,
        "cooldown_seconds": r.cooldown_seconds, "enabled": r.enabled,
    }


def alert_event(e: AlertEvent) -> dict:
    return {
        "id": e.id, "rule_id": e.rule_id, "tenant_id": e.tenant_id, "site_id": e.site_id,
        "device_id": e.device_id, "agent_id": e.agent_id, "title": e.title, "message": e.message,
        "severity": e.severity, "origin": e.origin or "central", "acknowledged": e.acknowledged, "acknowledged_by": e.acknowledged_by,
        "notified_to": e.notified_to or [], "notify_error": e.notify_error,
        "telegram_notified_to": e.telegram_notified_to or [], "telegram_error": e.telegram_error,
        "created_at": e.created_at,
    }


def monitor(m: UrlMonitor, site_name: str | None = None, tenant_id: int | None = None,
            tenant_name: str | None = None) -> dict:
    return {
        "id": m.id, "site_id": m.site_id, "site_name": site_name, "tenant_id": tenant_id,
        "tenant_name": tenant_name, "name": m.name, "url": m.url,
        "interval_seconds": m.interval_seconds, "timeout_seconds": m.timeout_seconds,
        "expected_status": m.expected_status, "keyword": m.keyword,
        "down_threshold_seconds": m.down_threshold_seconds, "ssl_warn_days": m.ssl_warn_days,
        "verify_tls": m.verify_tls, "enabled": m.enabled, "status": m.status,
        "down_since": m.down_since, "down_alerted": m.down_alerted, "last_check": m.last_check,
        "last_status_code": m.last_status_code, "last_response_ms": m.last_response_ms,
        "last_error": m.last_error, "ssl_expires_at": m.ssl_expires_at, "ssl_issuer": m.ssl_issuer,
    }
