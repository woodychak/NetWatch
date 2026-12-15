from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, EmailStr, Field, field_validator


class LoginIn(BaseModel):
    email: str
    password: str


class TenantIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    retention_days: int = Field(30, ge=1, le=3650)
    upload_logs: bool = False  # privacy-first: raw logs stay on the collector unless enabled


LOCAL_RETENTION_DAYS = (1, 3650)
LOCAL_MAX_ROWS = (10_000, 100_000_000)


class SiteIn(BaseModel):
    tenant_id: int
    name: str = Field(min_length=1, max_length=120)
    location: str = ""
    upload_logs: bool | None = None  # None = inherit tenant, True = upload, False = local-only
    # collector local-log retention; None = collector default. Omitted on update = keep current value.
    local_log_retention_days: int | None = Field(None, ge=LOCAL_RETENTION_DAYS[0], le=LOCAL_RETENTION_DAYS[1])
    local_log_max_rows: int | None = Field(None, ge=LOCAL_MAX_ROWS[0], le=LOCAL_MAX_ROWS[1])


class LocalLogRetentionIn(BaseModel):
    """PUT /api/sites/{id}/local-log-retention. null = use the collector's default; omitted = keep."""
    local_log_retention_days: int | None = Field(None, ge=LOCAL_RETENTION_DAYS[0], le=LOCAL_RETENTION_DAYS[1])
    local_log_max_rows: int | None = Field(None, ge=LOCAL_MAX_ROWS[0], le=LOCAL_MAX_ROWS[1])


class SnmpV3In(BaseModel):
    username: str
    auth_protocol: Literal["SHA", "MD5", "SHA256"] = "SHA"
    auth_key: str | None = None
    priv_protocol: Literal["AES", "DES", "NONE"] = "AES"
    priv_key: str | None = None


class DeviceIn(BaseModel):
    site_id: int
    name: str = Field(min_length=1, max_length=120)
    ip: str = Field(min_length=1, max_length=64)
    vendor: str = "other"
    device_type: str = "other"
    model: str = ""
    poll_snmp: bool = False
    snmp_version: Literal["2c", "3"] = "2c"
    snmp_port: int = Field(161, ge=1, le=65535)
    snmp_community: str | None = None  # write-only; None = keep existing
    snmp_v3: SnmpV3In | None = None
    poll_redfish: bool = False
    redfish_url: str | None = None
    redfish_username: str | None = None
    redfish_password: str | None = None  # write-only; None = keep existing
    redfish_verify_tls: bool = False

    @field_validator("ip")
    @classmethod
    def _ip(cls, v: str) -> str:
        import ipaddress

        ipaddress.ip_address(v.strip())
        return v.strip()


class UserIn(BaseModel):
    email: EmailStr
    full_name: str = ""
    password: str | None = Field(None, min_length=8)
    role: Literal["admin", "viewer"] = "viewer"
    tenant_id: int | None = None
    active: bool = True


class TokenIn(BaseModel):
    description: str = ""
    max_uses: int = Field(1, ge=1, le=1000)
    ttl_hours: int = Field(24, ge=1, le=24 * 30)


class AlertRuleIn(BaseModel):
    tenant_id: int | None = None
    name: str = Field(min_length=1, max_length=200)
    rule_type: Literal["device_offline", "keyword", "agent_offline", "website_down", "ssl_expiry"]
    keyword: str | None = None
    max_severity: int | None = Field(None, ge=0, le=7)
    severity: Literal["critical", "warning", "info"] = "warning"
    cooldown_seconds: int = Field(300, ge=0, le=86400)
    enabled: bool = True


class RecipientIn(BaseModel):
    scope: Literal["tenant", "site", "rule"]
    scope_id: int
    email: EmailStr


class SmtpIn(BaseModel):
    host: str = Field(min_length=1)
    port: int = Field(1025, ge=1, le=65535)
    security: Literal["none", "starttls", "ssl"] = "none"
    username: str = ""
    password: str | None = None  # None = keep existing, "" = clear
    from_addr: EmailStr
    enabled: bool = True


class TestEmailIn(BaseModel):
    to: EmailStr


class UrlMonitorIn(BaseModel):
    site_id: int
    name: str = Field(min_length=1, max_length=120)
    url: str = Field(min_length=8, max_length=500)
    interval_seconds: int = Field(60, ge=10, le=3600)
    timeout_seconds: int = Field(10, ge=1, le=120)
    expected_status: int = Field(200, ge=100, le=599)
    keyword: str | None = None
    down_threshold_seconds: int = Field(300, ge=0, le=86400)
    ssl_warn_days: int = Field(14, ge=0, le=365)
    verify_tls: bool = True
    enabled: bool = True

    @field_validator("url")
    @classmethod
    def _url(cls, v: str) -> str:
        from urllib.parse import urlparse

        p = urlparse(v.strip())
        if p.scheme not in ("http", "https") or not p.hostname:
            raise ValueError("URL must be http:// or https:// with a host")
        return v.strip()

    @field_validator("keyword")
    @classmethod
    def _kw(cls, v: str | None) -> str | None:
        return v.strip() or None if v else None


# ---- agent API (collector -> central) ----
class EnrollIn(BaseModel):
    token: str
    csr_pem: str
    name: str = Field(min_length=1, max_length=120)
    hostname: str = ""
    version: str = ""


class HeartbeatIn(BaseModel):
    version: str = ""
    hostname: str = ""
    buffer_depth: int = 0
    uptime_seconds: float = 0
    config_version: int = 0
    stats: dict = {}


class LogIn(BaseModel):
    ts: datetime
    source_ip: str
    hostname: str = ""
    app_name: str = ""
    facility: int = Field(1, ge=0, le=23)
    severity: int = Field(6, ge=0, le=7)
    message: str = ""
    raw: str = ""
    transport: str = "udp"
    device_time: str = ""


class MetricIn(BaseModel):
    device_id: int
    ts: datetime
    source: Literal["snmp", "redfish"]
    reachable: bool
    error: str | None = None
    data: dict = {}


class UrlCheckIn(BaseModel):
    monitor_id: int
    ts: datetime
    ok: bool
    status_code: int | None = None
    response_ms: float | None = None
    error: str | None = None
    ssl_expires_at: datetime | None = None
    ssl_issuer: str | None = None


class IngestIn(BaseModel):
    logs: list[LogIn] = []
    metrics: list[MetricIn] = []
    url_checks: list[UrlCheckIn] = []


class CollectorAlertIn(BaseModel):
    """A keyword rule matched on the collector (local-only log mode).

    Deliberately carries no log message/raw text: only which rule matched, where and when.
    """
    event_id: str = Field(min_length=8, max_length=64)  # collector-generated, for de-duplication
    rule_id: int
    ts: datetime
    source_ip: str = Field(max_length=64)
    hostname: str = Field("", max_length=255)
    app_name: str = Field("", max_length=128)
    severity: int = Field(6, ge=0, le=7)
    match_count: int = Field(1, ge=1)  # matches folded into this event (cooldown)


class CollectorAlertsIn(BaseModel):
    alerts: list[CollectorAlertIn] = Field(default_factory=list, max_length=1000)


class LocalLogQueryIn(BaseModel):
    """Search of a local-only site's collector store (UI -> central -> collector). Nothing is stored."""
    q: str = Field("", max_length=200)
    ip: str = Field("", max_length=64)                # exact, prefix* or CIDR
    since_minutes: int | None = Field(None, ge=1, le=60 * 24 * 400)
    start: datetime | None = Field(None, alias="from")
    end: datetime | None = Field(None, alias="to")
    max_severity: int | None = Field(None, ge=0, le=7)
    limit: int = Field(200, ge=1, le=500)

    model_config = {"populate_by_name": True}


class LocalLogRowIn(BaseModel):
    ts: str = Field("", max_length=64)
    source_ip: str = Field("", max_length=64)
    hostname: str | None = Field("", max_length=255)
    app_name: str | None = Field("", max_length=128)
    severity: int | None = Field(None, ge=0, le=7)
    message: str | None = Field("", max_length=16384)


class LocalLogResultIn(BaseModel):
    rows: list[LocalLogRowIn] = Field(default_factory=list, max_length=500)
    total: int = 0                  # matching rows (counted up to total_cap)
    total_capped: bool = False      # True: more than `total` rows match
    truncated: bool = False         # True: more rows matched than were returned
    store_rows: int | None = None   # rows in the collector's local store
    oldest: str | None = None       # oldest row kept (retention)
    error: str = Field("", max_length=500)


class HostMappingIn(BaseModel):
    """One hostname -> IP override for a site's collector."""
    hostname: str = Field(max_length=254)
    ip: str = Field(max_length=64)
    note: str = Field("", max_length=200)

    @field_validator("hostname")
    @classmethod
    def _host(cls, v: str) -> str:
        from .hostmap import normalize_hostname
        return normalize_hostname(v)

    @field_validator("ip")
    @classmethod
    def _ip(cls, v: str) -> str:
        from .hostmap import normalize_ip
        return normalize_ip(v)

    @field_validator("note")
    @classmethod
    def _note(cls, v: str) -> str:
        return v.strip()


class HostImportIn(BaseModel):
    """Paste a hosts file (``text``) or send parsed ``entries``.
    mode "merge": add new / update existing hostnames; "replace": the site's list becomes exactly this.
    dry_run: only parse/validate and report what would change."""
    text: str | None = Field(None, max_length=200_000)
    entries: list[HostMappingIn] | None = Field(None, max_length=2000)
    mode: Literal["merge", "replace"] = "merge"
    dry_run: bool = False


AssetType = Literal["server", "switch", "firewall", "ap", "nas", "pc", "printer", "ups", "phone", "other"]
AssetStatus = Literal["in_use", "spare", "repair", "retired"]


class AssetIn(BaseModel):
    """IT asset (create / full update). tenant_id is fixed after creation."""
    tenant_id: int
    site_id: int | None = None
    device_id: int | None = None           # optional link to a monitored device of the same tenant
    asset_tag: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    asset_type: AssetType = "other"
    brand: str = Field("", max_length=100)
    model: str = Field("", max_length=120)
    serial_number: str = Field("", max_length=120)
    ip: str = Field("", max_length=64)
    mac: str = Field("", max_length=32)
    hostname: str = Field("", max_length=254)
    location: str = Field("", max_length=200)
    assigned_user: str = Field("", max_length=200)
    purchase_date: date | None = None
    supplier: str = Field("", max_length=200)
    cost: Decimal | None = Field(None, ge=0, lt=Decimal("1e10"), decimal_places=2)
    warranty_expiry: date | None = None
    status: AssetStatus = "in_use"
    notes: str = Field("", max_length=5000)

    @field_validator("asset_tag", "name", "brand", "model", "serial_number", "location", "assigned_user", "supplier")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        return v

    @field_validator("asset_tag", "name")
    @classmethod
    def _required(cls, v: str) -> str:
        if not v:
            raise ValueError("must not be empty")
        return v

    @field_validator("ip")
    @classmethod
    def _ip(cls, v: str) -> str:
        from .assets import normalize_ip
        return normalize_ip(v)

    @field_validator("mac")
    @classmethod
    def _mac(cls, v: str) -> str:
        from .assets import normalize_mac
        return normalize_mac(v)

    @field_validator("hostname")
    @classmethod
    def _host(cls, v: str) -> str:
        from .assets import normalize_asset_hostname
        return normalize_asset_hostname(v)


class AssetImportIn(BaseModel):
    """CSV text, or an .xlsx file as base64. Rows are matched on (tenant, asset tag): new tags are created,
    existing ones updated. Nothing is written if any row is invalid. dry_run: validate and preview only."""
    format: Literal["csv", "xlsx"] = "csv"
    content: str = Field(max_length=10_000_000)  # CSV text or base64 xlsx
    tenant_id: int | None = None  # default tenant for rows without a Tenant column (required for admins then)
    dry_run: bool = False

