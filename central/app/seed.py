"""Demo data for local development. Only reserved example domains are used for e-mail."""
import hashlib
import logging
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .config import get_settings
from .crypto import encrypt
from .models import (AlertRecipient, AlertRule, Device, EnrollmentToken, Site, SmtpSettings, Tenant,
                     UrlMonitor, User, utcnow)
from .security import hash_password

log = logging.getLogger("netwatch.seed")

DEMO_USERS = [
    ("admin@netwatch.example.com", "Zen IT Admin", "Admin123!", "admin", None),
    ("viewer@acme.example.com", "Acme NOC (read-only)", "Viewer123!", "viewer", "Acme Corp"),
    ("viewer@globex.example.com", "Globex IT (read-only)", "Viewer123!", "viewer", "Globex Ltd"),
]

# (site, name, ip, vendor, type, model, kind)
DEMO_DEVICES = [
    ("HK-DC1", "hk-core-sw01", "10.89.0.11", "cisco", "switch", "Catalyst 9300-48P", "snmp"),
    ("HK-DC1", "hk-fw01", "10.89.0.12", "fortinet", "firewall", "FortiGate 200F", "snmp"),
    ("HK-DC1", "hk-esx01-idrac", "10.89.0.13", "dell", "server", "PowerEdge R750 (iDRAC9)", "redfish"),
    ("HK-DC1", "hk-esx02-ilo", "10.89.0.14", "hpe", "server", "ProLiant DL380 Gen10 (iLO 5)", "redfish"),
    ("SG-DC1", "sg-edge-rtr01", "10.89.0.21", "cisco", "router", "ISR 4331", "snmp"),
    ("SG-DC1", "sg-db01-xcc", "10.89.0.22", "lenovo", "server", "ThinkSystem SR650 (XCC)", "redfish"),
]

# (site, name, url, interval, keyword, threshold, verify_tls)
DEMO_MONITORS = [
    ("HK-DC1", "Acme Shop", "http://shop.acme.test:8081/", 30, None, 120, True),
    ("HK-DC1", "Acme Staff Portal", "https://portal.acme.test:8443/", 60, "Staff Portal", 300, False),
    ("HK-DC1", "Acme Orders API", "http://api.acme.test:8082/health", 30, "healthy", 120, True),
    ("SG-DC1", "Globex Intranet", "https://intranet.globex.test:8444/", 60, None, 300, False),
]


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def seed(db: AsyncSession) -> None:
    settings = get_settings()
    if (await db.execute(select(User).limit(1))).first():
        await _ensure_dev_tokens(db)
        return
    log.info("seeding demo data")
    # Acme uploads logs to central; Globex is privacy-first: logs stay on the SG-DC1 collector,
    # central only sees device/website status and collector-side keyword alerts.
    acme = Tenant(name="Acme Corp", retention_days=30, upload_logs=True)
    globex = Tenant(name="Globex Ltd", retention_days=14, upload_logs=False)
    db.add_all([acme, globex])
    await db.flush()
    tenants = {"Acme Corp": acme, "Globex Ltd": globex}
    sites = {
        "HK-DC1": Site(tenant_id=acme.id, name="HK-DC1", location="Hong Kong, Kwai Chung DC"),
        "SG-DC1": Site(tenant_id=globex.id, name="SG-DC1", location="Singapore, Jurong DC"),
    }
    db.add_all(sites.values())
    await db.flush()

    for email, name, pw, role, tname in DEMO_USERS:
        db.add(User(email=email, full_name=name, password_hash=hash_password(pw), role=role,
                    tenant_id=tenants[tname].id if tname else None))

    for site, name, ip, vendor, dtype, model, kind in DEMO_DEVICES:
        d = Device(site_id=sites[site].id, name=name, ip=ip, vendor=vendor, device_type=dtype, model=model)
        if kind == "snmp":
            d.poll_snmp, d.snmp_version, d.snmp_port = True, "2c", 161
            d.snmp_community_enc = encrypt("public-sim")
        else:
            d.poll_redfish = True
            d.redfish_url = f"http://{ip}:8000"
            d.redfish_username = "root"
            d.redfish_password_enc = encrypt("calvin-sim")
        db.add(d)

    for site, name, url, interval, kw, threshold, verify in DEMO_MONITORS:
        db.add(UrlMonitor(site_id=sites[site].id, name=name, url=url, interval_seconds=interval, keyword=kw,
                          down_threshold_seconds=threshold, verify_tls=verify, timeout_seconds=5))

    rules = [
        AlertRule(name="Device offline", rule_type="device_offline", severity="critical", cooldown_seconds=300),
        AlertRule(name="Agent offline", rule_type="agent_offline", severity="critical", cooldown_seconds=600),
        AlertRule(name="HA failover", rule_type="keyword", keyword="HA failover", severity="critical",
                  cooldown_seconds=300),
        AlertRule(name="PSU failure", rule_type="keyword", keyword="PSU failure", severity="critical",
                  cooldown_seconds=300),
        AlertRule(name="Website down", rule_type="website_down", severity="critical", cooldown_seconds=0),
        AlertRule(name="SSL certificate expiring", rule_type="ssl_expiry", severity="warning",
                  cooldown_seconds=0),
        AlertRule(name="Hardware component failure", rule_type="component_health", severity="critical",
                  cooldown_seconds=3600),
    ]
    db.add_all(rules)
    await db.flush()
    ha_rule = rules[2]
    db.add_all([
        AlertRecipient(scope="tenant", scope_id=acme.id, email="noc@acme.example.com"),
        AlertRecipient(scope="site", scope_id=sites["HK-DC1"].id, email="hk-dc-team@acme.example.com"),
        AlertRecipient(scope="tenant", scope_id=globex.id, email="it-ops@globex.example.com"),
        AlertRecipient(scope="tenant", scope_id=globex.id, email="cio@globex.example.com"),
        AlertRecipient(scope="rule", scope_id=ha_rule.id, email="security@netwatch.example.com"),
    ])
    db.add(SmtpSettings(id=1, host="mailpit", port=1025, security="none",
                        from_addr="netwatch-alerts@netwatch.example.com", enabled=True))
    await db.commit()
    await _ensure_dev_tokens(db)
    log.info("seed complete")


async def _ensure_dev_tokens(db: AsyncSession) -> None:
    spec = get_settings().dev_enroll_tokens
    for part in filter(None, (p.strip() for p in spec.split(","))):
        site_name, _, token = part.partition("=")
        site = (await db.execute(select(Site).where(Site.name == site_name.strip()))).scalar_one_or_none()
        if not site or not token:
            continue
        h = _hash(token.strip())
        if (await db.execute(select(EnrollmentToken).where(EnrollmentToken.token_hash == h))).first():
            continue
        db.add(EnrollmentToken(site_id=site.id, token_hash=h, token_prefix=token.strip()[:10],
                               description="dev seed token (reusable)", max_uses=1000,
                               expires_at=utcnow() + timedelta(days=3650), created_by="seed"))
    await db.commit()
