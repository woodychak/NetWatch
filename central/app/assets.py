"""IT asset register: enums, field normalisation, warranty state and the column spec shared by
CSV / Excel export and import."""
import ipaddress
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from .hostmap import normalize_hostname
from .models import ASSET_STATUSES, ASSET_TYPES, Asset

TYPE_LABELS = {"server": "Server", "switch": "Switch", "firewall": "Firewall", "ap": "Access point", "nas": "NAS",
               "pc": "PC / laptop", "printer": "Printer", "ups": "UPS", "phone": "Phone", "other": "Other"}
STATUS_LABELS = {"in_use": "In use", "spare": "Spare", "repair": "Repair", "retired": "Retired"}
WARRANTY_SOON_DAYS = 90

assert set(TYPE_LABELS) == set(ASSET_TYPES) and set(STATUS_LABELS) == set(ASSET_STATUSES)


def today() -> date:
    return datetime.now(timezone.utc).date()


def normalize_mac(value: str) -> str:
    """Accept AA:BB:CC:DD:EE:FF, aa-bb-..., aabb.ccdd.eeff or aabbccddeeff; return AA:BB:CC:DD:EE:FF."""
    v = (value or "").strip()
    if not v:
        return ""
    hexes = re.sub(r"[:\-.\s]", "", v)
    if not re.fullmatch(r"[0-9A-Fa-f]{12}", hexes) or not re.fullmatch(
            r"[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}|[0-9A-Fa-f]{4}(\.[0-9A-Fa-f]{4}){2}|[0-9A-Fa-f]{12}", v):
        raise ValueError(f"invalid MAC address {value!r} (e.g. AA:BB:CC:DD:EE:FF)")
    return ":".join(hexes[i:i + 2] for i in range(0, 12, 2)).upper()


def normalize_ip(value: str) -> str:
    v = (value or "").strip()
    if not v:
        return ""
    try:
        return str(ipaddress.ip_address(v))
    except ValueError:
        raise ValueError(f"invalid IP address {value!r}") from None


def normalize_asset_hostname(value: str) -> str:
    v = (value or "").strip()
    return normalize_hostname(v) if v else ""


def _enum(value: str, labels: dict[str, str], what: str) -> str:
    v = (value or "").strip().lower()
    for code, label in labels.items():
        if v in (code, label.lower(), label.lower().replace(" ", ""), label.lower().replace(" / ", "/")):
            return code
    raise ValueError(f"invalid {what} {value!r} (one of: {', '.join(labels.values())})")


def parse_type(value: str) -> str:
    return _enum(value, TYPE_LABELS, "type")


def parse_status(value: str) -> str:
    return _enum(value, STATUS_LABELS, "status")


def warranty_state(expiry: date | None, ref: date | None = None) -> str:
    """none | expired | expiring (within 90 days) | ok"""
    if expiry is None:
        return "none"
    ref = ref or today()
    if expiry < ref:
        return "expired"
    if expiry <= ref + timedelta(days=WARRANTY_SOON_DAYS):
        return "expiring"
    return "ok"


def serialize(a: Asset, tenant_name: str | None = None, site_name: str | None = None,
              device_name: str | None = None) -> dict:
    ws = warranty_state(a.warranty_expiry)
    return {
        "id": a.id, "tenant_id": a.tenant_id, "tenant_name": tenant_name, "site_id": a.site_id, "site_name": site_name,
        "device_id": a.device_id, "device_name": device_name,
        "asset_tag": a.asset_tag, "name": a.name, "asset_type": a.asset_type, "type_label": TYPE_LABELS.get(a.asset_type),
        "brand": a.brand, "model": a.model, "serial_number": a.serial_number, "ip": a.ip, "mac": a.mac,
        "hostname": a.hostname, "location": a.location, "assigned_user": a.assigned_user,
        "purchase_date": a.purchase_date.isoformat() if a.purchase_date else None, "supplier": a.supplier,
        "cost": float(a.cost) if a.cost is not None else None,
        "warranty_expiry": a.warranty_expiry.isoformat() if a.warranty_expiry else None,
        "warranty_state": ws,
        "warranty_days_left": (a.warranty_expiry - today()).days if a.warranty_expiry else None,
        "status": a.status, "status_label": STATUS_LABELS.get(a.status), "notes": a.notes,
        "last_seen": a.last_seen, "created_at": a.created_at, "updated_at": a.updated_at,
    }


# Fields compared / audited (DB values, JSON friendly)
FIELDS = ("asset_tag", "name", "asset_type", "site_id", "device_id", "brand", "model", "serial_number", "ip", "mac",
          "hostname", "location", "assigned_user", "purchase_date", "supplier", "cost", "warranty_expiry", "status",
          "notes")


def snapshot(a: Asset) -> dict:
    out = {}
    for f in FIELDS:
        v = getattr(a, f)
        if isinstance(v, date):
            v = v.isoformat()
        elif isinstance(v, Decimal):
            v = float(v)
        out[f] = v
    return out


def diff(old: dict, new: dict) -> dict:
    return {k: {"old": old.get(k), "new": new.get(k)} for k in FIELDS if old.get(k) != new.get(k)}


# ------------------------------------------------------------------ export / import columns
# (header, key, kind) - kind: text | date | money; "site" / "tenant" are names
COLUMNS = [
    ("Asset tag", "asset_tag", "text"), ("Name", "name", "text"), ("Type", "type_label", "text"),
    ("Status", "status_label", "text"), ("Tenant", "tenant_name", "text"), ("Site", "site_name", "text"),
    ("Brand", "brand", "text"), ("Model", "model", "text"), ("Serial number", "serial_number", "text"),
    ("IP address", "ip", "text"), ("MAC address", "mac", "text"), ("Hostname", "hostname", "text"),
    ("Location", "location", "text"), ("Assigned user", "assigned_user", "text"),
    ("Purchase date", "purchase_date", "date"), ("Supplier", "supplier", "text"), ("Cost", "cost", "money"),
    ("Warranty expiry", "warranty_expiry", "date"), ("Linked device", "device_name", "text"),
    ("Notes", "notes", "text"),
]
HEADER_KEYS = {h.lower(): k for h, k, _ in COLUMNS}
HEADER_KEYS.update({k: k for _, k, _ in COLUMNS})
HEADER_KEYS.update({"type": "type_label", "asset_type": "type_label", "status": "status_label",
                    "tenant": "tenant_name", "site": "site_name", "ip": "ip", "mac": "mac"})


def parse_date(v) -> date | None:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"invalid date {v!r} (use YYYY-MM-DD)")


def parse_cost(v) -> Decimal | None:
    if v is None or v == "":
        return None
    try:
        d = Decimal(str(v).replace(",", "").strip())
    except InvalidOperation:
        raise ValueError(f"invalid cost {v!r}") from None
    if d < 0 or d >= Decimal("1e10"):
        raise ValueError(f"cost {v!r} out of range")
    return d.quantize(Decimal("0.01"))
