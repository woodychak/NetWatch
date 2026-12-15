"""Hardware component health from normalised collector metrics (SNMP vendor profiles and Redfish).

The collector reports components as lists of ``{"name", "health": OK|Warning|Critical|Unknown, ...}`` (see
collector/collector/snmp_profiles.py). This module turns them into faults, merges the SNMP and Redfish
results of one device, and diffs fault sets between polls for the component alert rule.
"""
import re
from datetime import datetime, timedelta, timezone

OK, WARN, CRIT = "OK", "Warning", "Critical"
RANK = {OK: 1, WARN: 2, CRIT: 3}
# list key -> label used in alerts and status reasons
SECTIONS = {
    "psus": "PSU", "fans": "Fan", "temperatures": "Temperature", "voltages": "Voltage", "sensors": "Sensor",
    "disks": "Disk", "volumes": "Volume", "controllers": "Controller", "dimms": "Memory", "cpus": "CPU",
    "supplies": "Supply", "ha_members": "HA member",
}
# a component name that already says what it is gets no label prefix ("PS2 Status", not "PSU PS2 Status")
SELF_DESCRIBING = {
    "psus": r"\bps|power|pwr|pem", "fans": r"fan", "temperatures": r"temp|tmp|thermal|inlet|exhaust",
    "voltages": r"volt|\d\s*v\b|\bv\w*\d", "sensors": r"sensor", "disks": r"disk|drive|hdd|ssd|nvme|bay",
    "volumes": r"volume|virtual|logical|raid|\bvd\d|pool", "controllers": r"controller|raid|perc|array|hba",
    "dimms": r"dimm|memory|mem\b", "cpus": r"cpu|proc", "supplies": r"toner|ink|drum|supply|fuser|waste",
    "ha_members": r"\bha\b|member|peer|local",
}
SUMMARIES = {"memory_health": "Memory", "cpu_health": "Processors", "storage_health": "Storage"}
META_KEYS = {"source", "ts", "_owners", "sources"}
SOURCE_STALE = timedelta(minutes=15)
MAX_FAULTS = 200


def norm_health(h) -> str | None:
    s = str(h or "").strip().lower()
    if s in ("ok", "normal", "good"):
        return OK
    if s in ("warning", "warn", "noncritical", "non-critical", "degraded"):
        return WARN
    if s in ("critical", "failed", "error", "nonrecoverable", "non-recoverable"):
        return CRIT
    return None


def faults(data: dict) -> tuple[set[str], dict[str, dict]]:
    """(sections present in this poll, {key: {"label", "health", "section", "detail"}}) for Warning/Critical."""
    present: set[str] = set()
    out: dict[str, dict] = {}
    if not isinstance(data, dict):
        return present, out
    for sec, label in SECTIONS.items():
        items = data.get(sec)
        if not isinstance(items, list):
            continue
        present.add(sec)
        for i, it in enumerate(items[:128]):
            if not isinstance(it, dict):
                continue
            h = norm_health(it.get("health"))
            if h not in (WARN, CRIT):
                continue
            name = str(it.get("name") or i)[:80]
            detail = it.get("state")
            if sec == "supplies" and it.get("level_pct") is not None:
                detail = f"{it['level_pct']}%"
            plain = re.search(SELF_DESCRIBING.get(sec, "$^"), name, re.I) or label.lower() in name.lower()
            out[f"{sec}:{name}"] = {"label": name if plain else f"{label} {name}",
                                    "health": h, "section": sec, "detail": str(detail)[:60] if detail else None}
    for key, label in SUMMARIES.items():
        if key in data:
            present.add(key)
            h = norm_health(data.get(key))
            if h in (WARN, CRIT):
                out[f"{key}:{label}"] = {"label": label, "health": h, "section": key, "detail": None}
    ups = data.get("ups")
    if isinstance(ups, dict):
        present.add("ups")
        h = norm_health(ups.get("health"))
        if h in (WARN, CRIT):
            why = [w for w, on in (("on battery", ups.get("on_battery")), ("replace battery", ups.get("replace_battery")),
                                   (f"battery {ups.get('battery_status')}", ups.get("battery_status") in ("low", "depleted", "fault")))
                   if on]
            out["ups:UPS"] = {"label": "UPS", "health": h, "section": "ups", "detail": ", ".join(why) or None}
    return present, out


def describe(f: dict) -> str:
    return f"{f['label']} {f['health']}" + (f" ({f['detail']})" if f.get("detail") else "")


# ------------------------------------------------------------------ metrics merge (SNMP + Redfish)
# where SNMP and Redfish report the same key (psus, disks, health …) the higher priority source is shown, so
# the page never alternates between the two views every poll (Redfish storage is also cached for 2 min)
SOURCE_PRIORITY = {"snmp": 2, "redfish": 1}


def merge_metrics(old: dict | None, source: str, data: dict, ts: datetime) -> dict:
    """Merge one poll result into the device's stored metrics. Each key is owned by one source: a device
    polled over both SNMP and Redfish shows both; for a key both report, SNMP (polled every cycle) wins and
    Redfish only fills the keys SNMP does not have. A source that stops reporting (polling switched off)
    drops its keys after 15 minutes. Faults of every source are tracked separately (``diff``)."""
    old = dict(old or {})
    owners: dict[str, list[str]] = {k: list(v) for k, v in (old.get("_owners") or {}).items()}
    sources: dict[str, str] = dict(old.get("sources") or {})
    if not owners and old:  # metrics stored before this version: owned by their single source
        owners = {old.get("source") or source: [k for k in old if k not in META_KEYS]}
        if old.get("ts"):
            sources.setdefault(old.get("source") or source, old["ts"])
    now = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
    for s, seen in list(sources.items()):
        try:
            stale = now - datetime.fromisoformat(seen) > SOURCE_STALE
        except (TypeError, ValueError):
            stale = True
        if s != source and stale:
            for k in owners.pop(s, []):
                old.pop(k, None)
            sources.pop(s, None)
    for k in owners.get(source, []):
        old.pop(k, None)
    rank = SOURCE_PRIORITY.get(source, 0)
    held = {k for s, keys in owners.items() if s != source and SOURCE_PRIORITY.get(s, 0) > rank for k in keys}
    mine = {k: v for k, v in (data or {}).items() if k not in held}
    merged = {k: v for k, v in old.items() if k not in META_KEYS}
    merged.update(mine)
    owners[source] = sorted(mine)
    for s in owners:
        if s != source:
            owners[s] = [k for k in owners[s] if k not in mine]
    sources[source] = now.isoformat()
    merged.update({"source": source, "ts": now.isoformat(), "_owners": owners, "sources": sources})
    return merged


def open_faults(state: dict | None) -> list[dict]:
    """Current faults of all poll sources (deduplicated by key), worst first."""
    out: dict[str, dict] = {}
    for st in (state or {}).values():
        for k, f in ((st or {}).get("faults") or {}).items():
            if k not in out or RANK.get(f.get("health"), 0) > RANK.get(out[k].get("health"), 0):
                out[k] = f
    return sorted(out.values(), key=lambda f: -RANK.get(f.get("health"), 0))


# ------------------------------------------------------------------ fault diff between polls
def diff(state: dict | None, source: str, data: dict, now: datetime) -> tuple[dict, dict, dict, bool]:
    """Compare this poll's faults with the stored state of the same source.

    Returns (new_state, newly_failed, recovered, baseline). ``baseline`` is True on the first poll of a
    source (no stored state): faults are recorded but not alerted, so an upgrade or a new device never sends
    a burst of alerts for conditions that already existed. A section missing from the poll (table timed
    out) keeps its previous faults instead of counting them as recovered."""
    state = dict(state or {})
    prev = state.get(source)
    present, cur = faults(data)
    baseline = prev is None
    old = dict((prev or {}).get("faults") or {})
    stamp = now.isoformat()
    kept = {k: v for k, v in old.items() if v.get("section") not in present}
    newly, recovered, merged = {}, {}, dict(kept)
    for k, f in cur.items():
        before = old.get(k)
        entry = {**f, "since": before["since"] if before else stamp, "alerted": bool(before and before.get("alerted"))}
        if not baseline and (before is None or RANK.get(f["health"], 0) > RANK.get(before.get("health"), 0)):
            newly[k] = entry
        merged[k] = entry
    for k, f in old.items():
        if f.get("section") in present and k not in cur:
            recovered[k] = f
    if len(merged) > MAX_FAULTS:
        merged = dict(list(merged.items())[:MAX_FAULTS])
    state[source] = {"faults": merged, "at": stamp}
    return state, newly, recovered, baseline
