"""Host mappings (hostname -> IP) per site: validation and Windows/Unix hosts-file parsing.

The collector applies them in-process for its own checks only; nothing touches /etc/hosts.
"""
import ipaddress
import re

MAX_ENTRIES = 500
_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def normalize_hostname(value: str) -> str:
    """RFC 1123 host name, lower-cased, trailing dot removed. Raises ValueError."""
    h = (value or "").strip().lower()
    if h.endswith("."):
        h = h[:-1]
    if not h or len(h) > 253:
        raise ValueError("hostname must be 1-253 characters")
    labels = h.split(".")
    if not all(_LABEL.match(lbl) for lbl in labels):
        raise ValueError(f"invalid hostname {value!r} (letters, digits, '-' and '.' only; labels up to 63 "
                         "characters, not starting or ending with '-')")
    try:  # "10.0.0.1" passes the label rules but is an address, not a name
        ipaddress.ip_address(h)
    except ValueError:
        pass
    else:
        raise ValueError(f"{value!r} is an IP address, not a hostname")
    if labels[-1].isdigit():
        raise ValueError(f"invalid hostname {value!r} (last label cannot be numeric)")
    return h


def normalize_ip(value: str) -> str:
    """IPv4 / IPv6 address in canonical form. Raises ValueError."""
    v = (value or "").strip()
    if v.startswith("[") and v.endswith("]"):
        v = v[1:-1]
    try:
        ip = ipaddress.ip_address(v)
    except ValueError:
        raise ValueError(f"invalid IP address {value!r}") from None
    if getattr(ip, "scope_id", None):
        raise ValueError(f"scoped IPv6 address {value!r} is not supported")
    return str(ip)


def parse_hosts_file(text: str) -> tuple[list[dict], list[dict]]:
    """Parse hosts-file lines: ``IP hostname [hostname ...] [# comment]``.

    Comments and blank lines are ignored; an inline comment becomes the note. Like Windows, the first
    entry for a hostname wins; later duplicates are reported. Returns (entries, problems)."""
    entries: list[dict] = []
    problems: list[dict] = []
    seen: dict[str, int] = {}
    for n, raw in enumerate((text or "").splitlines(), 1):
        line, _, comment = raw.partition("#")
        parts = line.split()
        if not parts:
            continue
        if len(parts) < 2:
            problems.append({"line": n, "text": raw.strip()[:200], "error": "expected: IP hostname [hostname ...]"})
            continue
        try:
            ip = normalize_ip(parts[0])
        except ValueError as exc:
            problems.append({"line": n, "text": raw.strip()[:200], "error": str(exc)})
            continue
        for name in parts[1:]:
            try:
                h = normalize_hostname(name)
            except ValueError as exc:
                problems.append({"line": n, "text": raw.strip()[:200], "error": str(exc)})
                continue
            if h in seen:
                problems.append({"line": n, "text": raw.strip()[:200],
                                 "error": f"duplicate hostname {h} (first defined on line {seen[h]}; ignored)"})
                continue
            seen[h] = n
            entries.append({"hostname": h, "ip": ip, "note": comment.strip()[:200]})
    return entries, problems
