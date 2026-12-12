"""Collector-side keyword alerting for local-only sites.

Central cannot match keyword rules on logs it never receives, so the collector evaluates the site's
enabled keyword rules (pushed in the remote config) and sends central only *that a rule matched*:
rule id, device IP/hostname, time, severity and a match count - never the log message itself.
"""
import time
import uuid


class LocalAlerter:
    def __init__(self, clock=time.monotonic) -> None:
        self.rules: list[dict] = []
        self._clock = clock
        self._last: dict[tuple, float] = {}

    def set_rules(self, rules: list[dict]) -> None:
        self.rules = [r for r in rules if (r.get("keyword") or "").strip()]
        valid = {r["id"] for r in self.rules}
        self._last = {k: v for k, v in self._last.items() if k[0] in valid}

    def match(self, items: list[dict]) -> list[dict]:
        """Return alert events for the parsed syslog items. Same semantics as central's keyword rules:
        case-insensitive substring, optional max severity, cooldown per (rule, source)."""
        if not self.rules or not items:
            return []
        out: dict[tuple, dict] = {}
        for rule in self.rules:
            kw = rule["keyword"].lower()
            max_sev = rule.get("max_severity")
            cooldown = rule.get("cooldown_seconds") or 0
            for it in items:
                if kw not in (it.get("message") or "").lower():
                    continue
                sev = int(it.get("severity", 6))
                if max_sev is not None and sev > max_sev:
                    continue
                key = (rule["id"], it.get("source_ip") or "")
                if key in out:  # same batch, already firing: fold into one event
                    out[key]["match_count"] += 1
                    continue
                now = self._clock()
                last = self._last.get(key)
                if last is not None and now - last < cooldown:
                    continue
                self._last[key] = now
                out[key] = {
                    "event_id": uuid.uuid4().hex,
                    "rule_id": rule["id"],
                    "ts": str(it.get("ts")),
                    "source_ip": it.get("source_ip") or "",
                    "hostname": (it.get("hostname") or "")[:255],
                    "app_name": (it.get("app_name") or "")[:128],
                    "severity": sev,
                    "match_count": 1,
                }
        return list(out.values())
