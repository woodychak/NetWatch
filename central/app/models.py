from datetime import date, datetime, timezone

from sqlalchemy import (JSON, BigInteger, Boolean, Date, DateTime, ForeignKey, Integer, Numeric, String, Text,
                        UniqueConstraint, false, text)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


TS = DateTime(timezone=True)


class Tenant(Base):
    __tablename__ = "tenants"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    retention_days: Mapped[int] = mapped_column(Integer, default=30)
    # Privacy-first: raw logs stay on the site collector unless explicitly enabled (SPEC §6).
    upload_logs: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    sites: Mapped[list["Site"]] = relationship(back_populates="tenant", cascade="all, delete-orphan")


def resolve_upload_logs(site_value: bool | None, tenant_value: bool) -> bool:
    """Site override wins; None inherits the tenant setting."""
    return bool(tenant_value) if site_value is None else bool(site_value)


class Site(Base):
    __tablename__ = "sites"
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    location: Mapped[str] = mapped_column(String(200), default="")
    config_version: Mapped[int] = mapped_column(Integer, default=1)
    # None = inherit tenant.upload_logs, True = force upload, False = force local-only
    upload_logs: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=None)
    # retention of the collector's local log store (local-only logs); None = collector's env default
    local_log_retention_days: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    local_log_max_rows: Mapped[int | None] = mapped_column(BigInteger, nullable=True, default=None)
    # bumped on every host-mapping change; the collector reports the version it applied
    host_map_version: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    tenant: Mapped[Tenant] = relationship(back_populates="sites")

    def effective_upload_logs(self, tenant: "Tenant") -> bool:
        return resolve_upload_logs(self.upload_logs, tenant.upload_logs)
    devices: Mapped[list["Device"]] = relationship(back_populates="site", cascade="all, delete-orphan")
    agents: Mapped[list["Agent"]] = relationship(back_populates="site", cascade="all, delete-orphan")


class Device(Base):
    __tablename__ = "devices"
    __table_args__ = (UniqueConstraint("site_id", "ip"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    ip: Mapped[str] = mapped_column(String(64))
    # auto (detect from sysObjectID) | cisco|fortinet|dell|hpe|lenovo|ibm|supermicro|aruba|juniper|mikrotik|
    # ubiquiti|paloalto|huawei|synology|qnap|apc|ups|printer|other (see collector snmp_profiles.VENDORS)
    vendor: Mapped[str] = mapped_column(String(40), default="auto")
    device_type: Mapped[str] = mapped_column(String(40), default="other")  # switch|router|firewall|server|other
    model: Mapped[str] = mapped_column(String(120), default="")

    poll_snmp: Mapped[bool] = mapped_column(Boolean, default=False)
    snmp_version: Mapped[str] = mapped_column(String(4), default="2c")
    snmp_port: Mapped[int] = mapped_column(Integer, default=161)
    snmp_community_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    # v3: {"username","auth_protocol","priv_protocol","auth_key_enc","priv_key_enc"}
    snmp_v3: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    poll_redfish: Mapped[bool] = mapped_column(Boolean, default=False)
    redfish_url: Mapped[str | None] = mapped_column(String(300), nullable=True)
    redfish_username: Mapped[str | None] = mapped_column(String(120), nullable=True)
    redfish_password_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    redfish_verify_tls: Mapped[bool] = mapped_column(Boolean, default=False)

    status: Mapped[str] = mapped_column(String(16), default="unknown")  # up|down|degraded|unknown
    status_reason: Mapped[str] = mapped_column(String(300), default="")
    status_changed_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    last_seen: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    last_poll: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    # hardware component faults per poll source, for component alerts (NULL = no poll yet -> baseline)
    component_state: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)

    site: Mapped[Site] = relationship(back_populates="devices")


class Agent(Base):
    __tablename__ = "agents"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    cert_fingerprint: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    cert_serial: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cert_expires_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    version: Mapped[str] = mapped_column(String(40), default="")
    hostname: Mapped[str] = mapped_column(String(120), default="")
    status: Mapped[str] = mapped_column(String(16), default="offline")  # online|offline|revoked
    last_heartbeat: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    buffer_depth: Mapped[int] = mapped_column(Integer, default=0)
    info: Mapped[dict] = mapped_column(JSON, default=dict)
    config_version_applied: Mapped[int] = mapped_column(Integer, default=0)
    enrolled_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    site: Mapped[Site] = relationship(back_populates="agents")


class EnrollmentToken(Base):
    __tablename__ = "enrollment_tokens"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    token_prefix: Mapped[str] = mapped_column(String(16))
    description: Mapped[str] = mapped_column(String(200), default="")
    expires_at: Mapped[datetime] = mapped_column(TS)
    max_uses: Mapped[int] = mapped_column(Integer, default=1)
    uses: Mapped[int] = mapped_column(Integer, default=0)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(200), unique=True)
    full_name: Mapped[str] = mapped_column(String(200), default="")
    password_hash: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(16), default="viewer")  # admin|viewer
    tenant_id: Mapped[int | None] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_login: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class AlertRule(Base):
    __tablename__ = "alert_rules"
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int | None] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=True)
    name: Mapped[str] = mapped_column(String(200))
    # device_offline|keyword|agent_offline|website_down|ssl_expiry|component_health
    rule_type: Mapped[str] = mapped_column(String(32))
    keyword: Mapped[str | None] = mapped_column(String(200), nullable=True)
    max_severity: Mapped[int | None] = mapped_column(Integer, nullable=True)  # match logs with severity <= value
    severity: Mapped[str] = mapped_column(String(16), default="warning")  # critical|warning|info
    cooldown_seconds: Mapped[int] = mapped_column(Integer, default=300)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class AlertRecipient(Base):
    __tablename__ = "alert_recipients"
    __table_args__ = (UniqueConstraint("scope", "scope_id", "email"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    scope: Mapped[str] = mapped_column(String(16))  # tenant|site|rule
    scope_id: Mapped[int] = mapped_column(Integer, index=True)
    email: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class TelegramRecipient(Base):
    """Telegram chat that receives alerts, routed like AlertRecipient."""

    __tablename__ = "telegram_recipients"
    __table_args__ = (UniqueConstraint("scope", "scope_id", "chat_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    scope: Mapped[str] = mapped_column(String(16))  # tenant|site|rule
    scope_id: Mapped[int] = mapped_column(Integer, index=True)
    chat_id: Mapped[str] = mapped_column(String(64))  # numeric ID (groups are negative) or @channelusername
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class AlertEvent(Base):
    __tablename__ = "alert_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    rule_id: Mapped[int | None] = mapped_column(ForeignKey("alert_rules.id", ondelete="SET NULL"), nullable=True)
    tenant_id: Mapped[int] = mapped_column(Integer, index=True)
    site_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    device_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    agent_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    title: Mapped[str] = mapped_column(String(300))
    message: Mapped[str] = mapped_column(Text, default="")
    severity: Mapped[str] = mapped_column(String(16), default="warning")
    # central = evaluated by central, collector = matched on the collector (local-only log mode)
    origin: Mapped[str] = mapped_column(String(16), default="central", server_default=text("'central'"))
    acknowledged: Mapped[bool] = mapped_column(Boolean, default=False)
    acknowledged_by: Mapped[str | None] = mapped_column(String(200), nullable=True)
    notified_to: Mapped[list] = mapped_column(JSON, default=list)
    notify_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    telegram_notified_to: Mapped[list | None] = mapped_column(JSON, nullable=True)
    telegram_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, index=True)


class SmtpSettings(Base):
    __tablename__ = "smtp_settings"
    id: Mapped[int] = mapped_column(primary_key=True)
    host: Mapped[str] = mapped_column(String(200), default="mailpit")
    port: Mapped[int] = mapped_column(Integer, default=1025)
    security: Mapped[str] = mapped_column(String(16), default="none")  # none|starttls|ssl
    username: Mapped[str] = mapped_column(String(200), default="")
    password_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    from_addr: Mapped[str] = mapped_column(String(200), default="netwatch-alerts@netwatch.example.com")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class TelegramSettings(Base):
    __tablename__ = "telegram_settings"
    id: Mapped[int] = mapped_column(primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    bot_token_enc: Mapped[str | None] = mapped_column(Text, nullable=True)  # Fernet; never returned by the API
    updated_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(TS, default=utcnow, index=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    user_email: Mapped[str] = mapped_column(String(200), default="")
    action: Mapped[str] = mapped_column(String(64))
    target_type: Mapped[str] = mapped_column(String(64), default="")
    target_id: Mapped[str] = mapped_column(String(64), default="")
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    ip: Mapped[str] = mapped_column(String(64), default="")


class UrlMonitor(Base):
    """Website / URL availability check, executed by the site's collector (SPEC §5)."""

    __tablename__ = "url_monitors"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    url: Mapped[str] = mapped_column(String(500))
    interval_seconds: Mapped[int] = mapped_column(Integer, default=60)
    timeout_seconds: Mapped[int] = mapped_column(Integer, default=10)
    expected_status: Mapped[int] = mapped_column(Integer, default=200)
    keyword: Mapped[str | None] = mapped_column(String(200), nullable=True)
    down_threshold_seconds: Mapped[int] = mapped_column(Integer, default=300)
    ssl_warn_days: Mapped[int] = mapped_column(Integer, default=14)
    verify_tls: Mapped[bool] = mapped_column(Boolean, default=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)

    status: Mapped[str] = mapped_column(String(16), default="unknown")  # up|failing|down|unknown
    down_since: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    down_alerted: Mapped[bool] = mapped_column(Boolean, default=False)
    last_check: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    last_status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_response_ms: Mapped[float | None] = mapped_column(nullable=True)
    last_error: Mapped[str] = mapped_column(String(500), default="")
    ssl_expires_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    ssl_issuer: Mapped[str] = mapped_column(String(300), default="")
    ssl_alerted_for: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)

    site: Mapped[Site] = relationship()


class SiteHostMapping(Base):
    """hostname -> IP override applied in-process by the site's collector (never /etc/hosts)."""
    __tablename__ = "site_host_mappings"
    __table_args__ = (UniqueConstraint("site_id", "hostname"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    hostname: Mapped[str] = mapped_column(String(253))  # lower-case, no trailing dot
    ip: Mapped[str] = mapped_column(String(64))         # normalised IPv4 / IPv6
    note: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TS, default=utcnow, onupdate=utcnow)


ASSET_TYPES = ("server", "switch", "firewall", "ap", "nas", "pc", "printer", "ups", "phone", "other")
ASSET_STATUSES = ("in_use", "spare", "repair", "retired")


class Asset(Base):
    """IT asset register entry. Belongs to a tenant, optionally to a site and to a monitored device."""
    __tablename__ = "assets"
    __table_args__ = (UniqueConstraint("tenant_id", "asset_tag"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id", ondelete="SET NULL"), nullable=True, index=True)
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id", ondelete="SET NULL"), nullable=True)
    asset_tag: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200))
    asset_type: Mapped[str] = mapped_column(String(16), default="other")   # ASSET_TYPES
    brand: Mapped[str] = mapped_column(String(100), default="")
    model: Mapped[str] = mapped_column(String(120), default="")
    serial_number: Mapped[str] = mapped_column(String(120), default="")
    ip: Mapped[str] = mapped_column(String(64), default="")
    mac: Mapped[str] = mapped_column(String(17), default="")              # AA:BB:CC:DD:EE:FF
    hostname: Mapped[str] = mapped_column(String(253), default="")
    location: Mapped[str] = mapped_column(String(200), default="")
    assigned_user: Mapped[str] = mapped_column(String(200), default="")
    purchase_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    supplier: Mapped[str] = mapped_column(String(200), default="")
    cost: Mapped[float | None] = mapped_column(Numeric(12, 2), nullable=True)
    warranty_expiry: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="in_use")     # ASSET_STATUSES
    notes: Mapped[str] = mapped_column(Text, default="")
    # last time network discovery saw this asset (matched by MAC / IP); None = never
    last_seen: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TS, default=utcnow, onupdate=utcnow)


class SiteDiscovery(Base):
    """Per-site network discovery settings, delivered to the site's collector with its config."""
    __tablename__ = "site_discovery"
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    subnets: Mapped[list] = mapped_column(JSON, default=list)            # ["10.0.0.0/24", ...] max /22 each
    interval_minutes: Mapped[int] = mapped_column(Integer, default=1440)  # 0 = only on "Scan now"
    ports: Mapped[list] = mapped_column(JSON, default=list)              # extra TCP ports to probe
    snmp_community_enc: Mapped[str | None] = mapped_column(Text, nullable=True)  # encrypted, never returned
    auto_update_assets: Mapped[bool] = mapped_column(Boolean, default=False)    # apply IP/hostname changes
    scan_request_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    scan_requested_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    last_scan_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    last_scan: Mapped[dict | None] = mapped_column(JSON, nullable=True)     # summary of the last report
    updated_at: Mapped[datetime] = mapped_column(TS, default=utcnow, onupdate=utcnow)


DISCOVERY_STATUSES = ("pending", "ignored", "added")


class DiscoveredDevice(Base):
    """A host found by a collector's network discovery. Deduplicated by MAC (per tenant), else site + IP."""
    __tablename__ = "discovered_devices"
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    ip: Mapped[str] = mapped_column(String(64))
    mac: Mapped[str | None] = mapped_column(String(17), nullable=True, index=True)
    hostname: Mapped[str] = mapped_column(String(253), default="")
    vendor: Mapped[str] = mapped_column(String(200), default="")
    guessed_type: Mapped[str] = mapped_column(String(16), default="other")
    guess_reason: Mapped[str] = mapped_column(String(200), default="")
    snmp: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    open_ports: Mapped[list] = mapped_column(JSON, default=list)
    alive_via: Mapped[str] = mapped_column(String(16), default="")
    first_seen: Mapped[datetime] = mapped_column(TS, default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(TS, default=utcnow)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # DISCOVERY_STATUSES
    asset_id: Mapped[int | None] = mapped_column(ForeignKey("assets.id", ondelete="SET NULL"), nullable=True)
    # suggested changes for the linked asset, e.g. {"ip": {"old": .., "new": ..}}; None = in sync
    suggestion: Mapped[dict | None] = mapped_column(JSON, nullable=True)

