"""Website / URL availability checks executed inside the customer site (SPEC §5)."""
import asyncio
import ssl
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx
from cryptography import x509

from .hostmap import hostmap

_cert_cache: dict[tuple[str, int], tuple[float, dict]] = {}
CERT_CACHE_SECONDS = 600


async def fetch_certificate(host: str, port: int, timeout: float) -> dict:
    """Read the server certificate even if it is self-signed or expired.

    Connects to the centrally mapped IP if there is one, but always sends the original hostname as SNI."""
    target = hostmap.resolve(host)
    key = (host, port, target)
    hit = _cert_cache.get(key)
    if hit and time.monotonic() - hit[0] < CERT_CACHE_SECONDS:
        return hit[1]
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    reader, writer = await asyncio.wait_for(asyncio.open_connection(target, port, ssl=ctx, server_hostname=host),
                                            timeout)
    try:
        der = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
    finally:
        writer.close()
    cert = x509.load_der_x509_certificate(der)
    info = {"ssl_expires_at": cert.not_valid_after_utc.isoformat(), "ssl_issuer": cert.issuer.rfc4514_string()}
    _cert_cache[key] = (time.monotonic(), info)
    return info


def _describe(exc: Exception, timeout: float) -> str:
    if isinstance(exc, httpx.TimeoutException):
        return f"timeout after {timeout:g}s"
    if isinstance(exc, httpx.ConnectError):
        msg = str(exc) or "connection failed"
        if "CERTIFICATE_VERIFY_FAILED" in msg:
            return "TLS certificate verification failed"
        return f"connection failed: {msg}"[:300]
    return f"{type(exc).__name__}: {exc}"[:300]


async def check(mon: dict) -> dict:
    url, timeout = mon["url"], float(mon.get("timeout_seconds") or 10)
    result = {"monitor_id": mon["id"], "ts": datetime.now(timezone.utc).isoformat(), "ok": False,
              "status_code": None, "response_ms": None, "error": None}
    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(**hostmap.client_kwargs(verify=bool(mon.get("verify_tls", True))),
                                     timeout=timeout,
                                     follow_redirects=True,
                                     headers={"User-Agent": "NetWatch-URL-Monitor/0.1"}) as client:
            r = await client.get(url)
        result["response_ms"] = round((time.perf_counter() - started) * 1000, 1)
        result["status_code"] = r.status_code
        expected = int(mon.get("expected_status") or 200)
        if r.status_code != expected:
            result["error"] = f"HTTP {r.status_code} (expected {expected})"
        elif mon.get("keyword") and mon["keyword"] not in r.text:
            result["error"] = f"keyword \"{mon['keyword']}\" not found in response"
        else:
            result["ok"] = True
    except Exception as exc:  # noqa: BLE001
        result["error"] = _describe(exc, timeout)
    p = urlparse(url)
    if p.scheme == "https" and p.hostname:
        try:
            result |= await fetch_certificate(p.hostname, p.port or 443, timeout)
        except Exception:  # noqa: BLE001 - certificate info is best effort
            pass
    return result
