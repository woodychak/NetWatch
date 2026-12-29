from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, EmailStr, Field, field_validator

from .telegram import normalize_chat_id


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
    """Keys are write-only: None/"" = keep the stored key. priv_protocol NONE = authNoPriv (stored priv key
    is removed). AES = AES-128-CFB, SHA256 = HMAC-SHA-256 (usmHMAC192SHA256AuthProtocol, RFC 7860)."""
    username: str = Field(min_length=1, max_length=64)
    auth_protocol: Literal["SHA", "MD5", "SHA256"] = "SHA"
    auth_key: str | None = Field(None, max_length=128)
    priv_protocol: Literal["AES", "DES", "NONE"] = "AES"
    priv_key: str | None = Field(None, max_length=128)

    @field_validator("auth_key", "priv_key")
    @classmethod
    def _key_len(cls, v: str | None) -> str | None:
        if v and len(v) < 8:  # RFC 3414: pass phrases shorter than 8 characters are rejected by agents
            raise ValueError("SNMPv3 keys must be at least 8 characters")
        return v or None


# device vendors (collector snmp_profiles.VENDORS): "auto" detects the SNMP profile from sysObjectID
DEVICE_VENDORS = ("auto", "dell", "hpe", "lenovo", "ibm", "supermicro", "cisco", "fortinet", "aruba", "juniper",
                  "mikrotik", "ubiquiti", "paloalto", "huawei", "synology", "qnap", "apc", "ups", "printer", "other")


class DeviceIn(BaseModel):
    site_id: int
    name: str = Field(min_length=1, max_length=120)
    ip: str = Field(min_length=1, max_length=64)
    vendor: str = "auto"  # new devices detect their profile; existing devices keep the stored value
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

    @field_validator("vendor")
    @classmethod
    def _vendor(cls, v: str) -> str:
        v = (v or "auto").strip().lower()
        if v not in DEVICE_VENDORS:
            raise ValueError(f"unknown vendor {v!r} (one of: {', '.join(DEVICE_VENDORS)})")
        return v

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
    rule_type: Literal["device_offline", "keyword", "agent_offline", "website_down", "ssl_expiry", "component_health"]
    keyword: str | None = None
    max_severity: int | None = Field(None, ge=0, le=7)
    severity: Literal["critical", "warning", "info"] = "warning"
    cooldown_seconds: int = Field(300, ge=0, le=86400)
    enabled: bool = True


MAX_BULK_ALERT_IDS = 500


class AlertIdsIn(BaseModel):
    """Bulk alert action (ack / delete); capped so one request cannot touch an unbounded set."""
    ids: list[int] = Field(min_length=1, max_length=MAX_BULK_ALERT_IDS)


class RecipientIn(BaseModel):
    scope: Literal["tenant", "site", "rule"]
    scope_id: int
    email: EmailStr


class TelegramRecipientIn(BaseModel):
    scope: Literal["tenant", "site", "rule"]
    scope_id: int
    chat_id: str = Field(max_length=64)

    @field_validator("chat_id")
    @classmethod
    def _chat_id(cls, v: str) -> str:
        return normalize_chat_id(v)


class TelegramIn(BaseModel):
    enabled: bool = False
    # Write-only. None / blank = keep the stored token. The format is checked in the router, not here, because
    # a 422 response echoes the rejected input.
    bot_token: str | None = None
    clear_token: bool = False  # delete the stored token (a new token in the same request wins)


class TestTelegramIn(BaseModel):
    chat_id: str = Field(max_length=64)

    @field_validator("chat_id")
    @classmethod
    def _chat_id(cls, v: str) -> str:
        return normalize_chat_id(v)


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


DISCOVERY_MIN_PREFIX = 22  # each subnet at most /22 (1024 addresses)


class DiscoverySettingsIn(BaseModel):
    """Per-site discovery settings. snmp_community: omitted / null = keep, "" = clear, text = replace.
    The community is stored encrypted and never returned (admins only see that one is set)."""
    enabled: bool = False
    subnets: list[str] = Field(default_factory=list, max_length=16)
    interval_minutes: int = Field(1440, ge=0, le=10080)   # 0 = only "Scan now"
    ports: list[int] = Field(default_factory=list, max_length=32)
    snmp_community: str | None = Field(None, max_length=64)
    auto_update_assets: bool = False

    @field_validator("subnets")
    @classmethod
    def _subnets(cls, v: list[str]) -> list[str]:
        import ipaddress
        out = []
        for raw in v:
            try:
                net = ipaddress.ip_network(str(raw).strip(), strict=False)
            except ValueError:
                raise ValueError(f"{raw!r} is not a valid CIDR subnet (e.g. 192.168.1.0/24)") from None
            if net.version != 4:
                raise ValueError(f"{raw!r}: only IPv4 subnets can be scanned")
            if net.prefixlen < DISCOVERY_MIN_PREFIX:
                raise ValueError(f"{raw!r} is larger than /{DISCOVERY_MIN_PREFIX}; split it into /22 or smaller")
            if net.is_loopback or net.is_multicast or net.is_unspecified or net.is_link_local or net.is_reserved:
                raise ValueError(f"{raw!r} is not a scannable LAN range")
            if str(net) not in out:
                out.append(str(net))
        return out

    @field_validator("interval_minutes")
    @classmethod
    def _interval(cls, v: int) -> int:
        if 0 < v < 15:
            raise ValueError("interval must be 0 (manual only) or at least 15 minutes")
        return v

    @field_validator("ports")
    @classmethod
    def _ports(cls, v: list[int]) -> list[int]:
        if any(not 0 < p < 65536 for p in v):
            raise ValueError("ports must be between 1 and 65535")
        return sorted(set(v))

    @field_validator("snmp_community")
    @classmethod
    def _community(cls, v: str | None) -> str | None:
        if v is not None and v != "" and (not v.isprintable() or v != v.strip()):
            raise ValueError("community must be printable text without leading/trailing spaces")
        return v


class DiscoveredIn(BaseModel):
    ip: str = Field(max_length=64)
    mac: str | None = Field(None, max_length=32)
    vendor: str | None = Field(None, max_length=200)
    hostname: str | None = Field(None, max_length=253)
    open_ports: list[int] = Field(default_factory=list, max_length=100)
    snmp: dict | None = None
    snmp_udp_161: bool = False
    guessed_type: str = Field("other", max_length=16)
    guess_reason: str = Field("", max_length=200)
    alive_via: str = Field("", max_length=16)

    @field_validator("ip")
    @classmethod
    def _ip(cls, v: str) -> str:
        from .assets import normalize_ip
        out = normalize_ip(v)
        if not out:
            raise ValueError("ip is required")
        return out

    @field_validator("mac")
    @classmethod
    def _mac(cls, v: str | None) -> str | None:
        from .assets import normalize_mac
        return normalize_mac(v or "") or None

    @field_validator("snmp")
    @classmethod
    def _snmp(cls, v: dict | None) -> dict | None:
        if not v:
            return None
        keys = ("sys_name", "sys_descr", "sys_object_id", "model", "serial")
        return {k: (str(v[k])[:500] if v.get(k) is not None else None) for k in keys}

    @field_validator("guessed_type")
    @classmethod
    def _type(cls, v: str) -> str:
        from .models import ASSET_TYPES
        return v if v in ASSET_TYPES else "other"


class DiscoveryResultIn(BaseModel):
    """A finished scan, reported by the collector. Contains no credentials."""
    scan_id: str = Field(max_length=64)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_s: float = 0
    subnets: list[str] = Field(default_factory=list, max_length=64)
    hosts_scanned: int = 0
    icmp: str | None = Field(None, max_length=16)
    errors: list[str] = Field(default_factory=list, max_length=100)
    reason: str = Field("", max_length=40)
    scan_request_id: str | None = Field(None, max_length=64)
    devices: list[DiscoveredIn] = Field(default_factory=list, max_length=4096)


class DiscoveryBulkAddIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=500)
    tag_prefix: str = Field("DISC-", min_length=1, max_length=40)


class DiscoveryLinkIn(BaseModel):
    asset_id: int

