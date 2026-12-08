"""Syslog parsing: RFC 5424, RFC 3164 (BSD), Cisco IOS and FortiGate key=value variants."""
import re
from datetime import datetime, timezone

PRI_RE = re.compile(r"^<(\d{1,3})>")
RFC5424_RE = re.compile(
    r"^1 (?P<ts>\S+) (?P<host>\S+) (?P<app>\S+) (?P<procid>\S+) (?P<msgid>\S+) "
    r"(?P<sd>-|(?:\[(?:[^\]\\]|\\.)*\])+)(?: (?P<msg>.*))?$", re.S)
RFC3164_TS = r"(?:[A-Z][a-z]{2} [ \d]\d \d{2}:\d{2}:\d{2}(?:\.\d+)?)"
RFC3164_RE = re.compile(rf"^\*?(?P<ts>{RFC3164_TS})(?: [A-Z]{{3,4}})?:? (?P<rest>.*)$", re.S)
TAG_RE = re.compile(r"^(?P<tag>[\w\-./]{1,48})(?:\[(?P<pid>[^\]]{1,16})\])?: ?(?P<msg>.*)$", re.S)
CISCO_SEQ_RE = re.compile(r"^(?:\d+: )?(?:(?P<host>[\w.\-]+): )?(?:\d+: )?")
CISCO_MNEMONIC_RE = re.compile(r"%(?P<mn>[A-Z0-9_]+-\d-[A-Z0-9_]+):")
KV_RE = re.compile(r'(\w+)=("(?:[^"\\]|\\.)*"|\S+)')
HOSTNAME_RE = re.compile(r"^[A-Za-z0-9][\w.\-]{0,253}$")

FORTI_LEVELS = {"emergency": 0, "alert": 1, "critical": 2, "error": 3, "warning": 4, "notice": 5,
                "information": 6, "debug": 7}


def _strip_bom(s: str) -> str:
    return s[1:] if s.startswith("﻿") else s


def parse(data: bytes | str, source_ip: str, transport: str = "udp", now: datetime | None = None) -> dict:
    text = data.decode("utf-8", errors="replace") if isinstance(data, bytes) else data
    text = text.strip("\r\n\x00 ")
    raw = text
    now = now or datetime.now(timezone.utc)
    out = {"ts": now.isoformat(), "source_ip": source_ip, "hostname": "", "app_name": "", "facility": 1,
           "severity": 5, "message": "", "raw": raw[:16384], "transport": transport, "device_time": ""}

    m = PRI_RE.match(text)
    if m:
        pri = int(m.group(1))
        if pri <= 191:
            out["facility"], out["severity"] = divmod(pri, 8)
        text = text[m.end():]

    if (m5 := RFC5424_RE.match(text)):
        out["device_time"] = m5["ts"] if m5["ts"] != "-" else ""
        out["hostname"] = m5["host"] if m5["host"] != "-" else ""
        out["app_name"] = m5["app"] if m5["app"] != "-" else ""
        msg = _strip_bom(m5["msg"] or "")
        if m5["sd"] != "-":
            msg = f"{msg} {m5['sd']}".strip()
        out["message"] = msg
        return _finish(out)

    if "devname=" in text and "logid=" in text:  # FortiGate key=value
        kv = {k: v.strip('"') for k, v in KV_RE.findall(text)}
        out["hostname"] = kv.get("devname", "")
        out["app_name"] = "fortigate"
        if "date" in kv and "time" in kv:
            out["device_time"] = f"{kv['date']} {kv['time']}"
        if kv.get("level") in FORTI_LEVELS and not m:
            out["severity"] = FORTI_LEVELS[kv["level"]]
        parts = [kv[k] for k in ("logdesc", "msg") if kv.get(k)]
        if len(parts) == 2 and parts[1].lower().startswith(parts[0].lower()):
            parts = [parts[1]]  # msg already starts with the description
        if not parts and kv.get("type") == "traffic":
            parts = [f"traffic {kv.get('action', '')}: {kv.get('srcip', '?')}:{kv.get('srcport', '')} -> "
                     f"{kv.get('dstip', '?')}:{kv.get('dstport', '')} {kv.get('service', '')}".strip()]
        extra = " ".join(f"{k}={kv[k]}" for k in ("type", "subtype", "srcip", "dstip", "action") if kv.get(k))
        out["message"] = (": ".join(dict.fromkeys(parts)) + (f" ({extra})" if extra else "")) or text
        return _finish(out)

    # Cisco: "<189>123: hk-core-sw01: *Dec  8 11:00:00.123: %LINK-3-UPDOWN: ..."
    cm = CISCO_SEQ_RE.match(text)
    rest = text
    cisco_host = ""
    if cm and cm.end() and CISCO_MNEMONIC_RE.search(text):
        cisco_host = cm["host"] or ""
        rest = text[cm.end():]

    if (m3 := RFC3164_RE.match(rest)):
        out["device_time"] = m3["ts"]
        rest = m3["rest"]
        # optional HOSTNAME before the tag
        first, _, remainder = rest.partition(" ")
        if not cisco_host and HOSTNAME_RE.match(first) and not first.endswith(":") and remainder \
                and not first.startswith("%"):
            out["hostname"] = first
            rest = remainder
    if cisco_host:
        out["hostname"] = cisco_host

    if (mn := CISCO_MNEMONIC_RE.match(rest)) or (rest.startswith("%") and (mn := CISCO_MNEMONIC_RE.search(rest))):
        out["app_name"] = mn["mn"]
        out["message"] = rest
    elif (mt := TAG_RE.match(rest)):
        out["app_name"] = mt["tag"]
        out["message"] = mt["msg"]
    else:
        out["message"] = rest
    return _finish(out)


def _finish(out: dict) -> dict:
    out["message"] = out["message"].strip()[:16384]
    out["hostname"] = out["hostname"][:255]
    out["app_name"] = out["app_name"][:128]
    return out


class FrameDecoder:
    """TCP syslog framing: RFC 6587 octet-counting ("123 <34>1 ...") or LF/NUL delimited."""

    def __init__(self, max_frame: int = 65536) -> None:
        self.buf = b""
        self.max_frame = max_frame

    def feed(self, data: bytes) -> list[bytes]:
        self.buf += data
        frames: list[bytes] = []
        while self.buf:
            if self.buf[:1].isdigit():
                sp = self.buf.find(b" ", 0, 8)
                if sp > 0 and self.buf[:sp].isdigit():
                    n = int(self.buf[:sp])
                    if len(self.buf) < sp + 1 + n:
                        break
                    frames.append(self.buf[sp + 1: sp + 1 + n])
                    self.buf = self.buf[sp + 1 + n:]
                    continue
            idx = min((i for i in (self.buf.find(b"\n"), self.buf.find(b"\x00")) if i >= 0), default=-1)
            if idx < 0:
                if len(self.buf) > self.max_frame:
                    frames.append(self.buf[: self.max_frame])
                    self.buf = b""
                break
            frame, self.buf = self.buf[:idx], self.buf[idx + 1:]
            if frame.strip():
                frames.append(frame)
        return frames
