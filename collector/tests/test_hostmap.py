"""Centrally managed host mappings on the collector: in-process override (never /etc/hosts), precedence,
and HTTPS that still sends the original hostname for SNI / certificate validation / Host header."""
import asyncio
import datetime as dt
import os
import ssl
from collections import Counter

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from collector import url_checker
from collector.hostmap import HostMap, MappedBackend, client_kwargs, hostmap, transport

HOST = "secure.example.test"  # .test never resolves in DNS: only the host map can make it reachable


# ------------------------------------------------------------------ unit
def test_apply_lookup_and_fallbacks():
    hm = HostMap()
    hm.apply(None)  # older central: no section
    assert hm.version is None and len(hm) == 0 and hm.resolve("intranet") == "intranet"
    hm.apply({"version": 3, "entries": [{"hostname": "Shop.Example.TEST.", "ip": "10.89.0.30"},
                                        {"hostname": "v6.example.test", "ip": "2001:DB8::1"},
                                        {"hostname": "bad.example.test", "ip": "not-an-ip"},
                                        {"ip": "10.0.0.1"}]})
    assert hm.version == 3 and len(hm) == 2
    assert hm.lookup("shop.example.test") == "10.89.0.30" and hm.resolve("SHOP.example.test.") == "10.89.0.30"
    assert hm.lookup("v6.example.test") == "2001:db8::1" and hm.lookup("other.example.test") is None
    stats = Counter()
    hm.publish(stats)
    assert stats["host_map_version"] == 3 and stats["host_map_count"] == 2
    hm.apply({"version": 4, "entries": []})  # central removed everything
    assert len(hm) == 0 and hm.version == 4


def test_etc_hosts_is_never_modified():
    before = open("/etc/hosts").read()
    HostMap().apply({"version": 1, "entries": [{"hostname": "shop.example.test", "ip": "10.89.0.30"}]})
    assert open("/etc/hosts").read() == before


def test_client_kwargs_unchanged_without_mappings():
    hm = HostMap()
    assert client_kwargs(verify=False, hm=hm) == {"verify": False}  # behaves exactly as before
    hm.apply({"version": 1, "entries": [{"hostname": "a.example.test", "ip": "10.0.0.1"}]})
    assert isinstance(client_kwargs(hm=hm)["transport"], httpx.AsyncHTTPTransport)


def test_backend_precedence_mapped_first_otherwise_normal_resolution():
    calls = []

    class Inner:
        async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
            calls.append((host, port))
            return "stream"

    hm = HostMap()
    hm.apply({"version": 1, "entries": [{"hostname": "shop.example.test", "ip": "10.89.0.30"}]})
    b = MappedBackend(Inner(), hm)
    asyncio.run(b.connect_tcp("Shop.Example.Test", 443))
    asyncio.run(b.connect_tcp("www.example.com", 443))   # unmapped: handed on unchanged (DNS / extra_hosts)
    assert calls == [("10.89.0.30", 443), ("www.example.com", 443)]


def test_transport_still_patches_pinned_httpcore():
    t = transport(hm=HostMap())
    assert isinstance(t._pool._network_backend, MappedBackend)


# ------------------------------------------------------------------ real HTTPS with SNI
@pytest.fixture
def tls_server(tmp_path):
    """HTTPS server on 127.0.0.1 with a CA-signed certificate valid ONLY for secure.example.test."""
    now = dt.datetime.now(dt.timezone.utc)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "NetWatch test CA")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
          .serial_number(1).not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=30))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
          .sign(ca_key, hashes.SHA256()))
    key = ec.generate_private_key(ec.SECP256R1())
    expires = (now + dt.timedelta(days=20)).replace(microsecond=0)
    cert = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)]))
            .issuer_name(ca_name).public_key(key.public_key()).serial_number(2)
            .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(expires)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
            .sign(ca_key, hashes.SHA256()))
    (tmp_path / "ca.pem").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    (tmp_path / "srv.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (tmp_path / "srv.key").write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                                         serialization.PrivateFormat.PKCS8,
                                                         serialization.NoEncryption()))
    return {"dir": tmp_path, "ca": str(tmp_path / "ca.pem"), "expires": expires}


async def serve(info):
    seen = {"sni": [], "host": []}
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(str(info["dir"] / "srv.pem"), str(info["dir"] / "srv.key"))
    ctx.sni_callback = lambda sock, name, c: seen["sni"].append(name)

    async def handle(reader, writer):
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode()
            seen["host"] += [ln.split(":", 1)[1].strip() for ln in head.split("\r\n") if ln.lower().startswith("host:")]
            body = b"NetWatch OK"
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n%s" % (len(body), body))
            await writer.drain()
        except Exception:  # cert-only probes close without a request
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=ctx)
    return server, server.sockets[0].getsockname()[1], seen


def test_https_via_mapping_sends_original_hostname_for_sni_cert_and_host_header(tls_server):
    async def body():
        server, port, seen = await serve(tls_server)
        hm = HostMap()
        url = f"https://{HOST}:{port}/"
        verify = ssl.create_default_context(cafile=tls_server["ca"])  # strict: hostname checked against cert
        async with server:
            # without a mapping the name does not resolve
            with pytest.raises(httpx.ConnectError):
                async with httpx.AsyncClient(transport=transport(verify=verify, hm=hm), timeout=5) as c:
                    await c.get(url)
            hm.apply({"version": 1, "entries": [{"hostname": HOST, "ip": "127.0.0.1"}]})
            async with httpx.AsyncClient(transport=transport(verify=verify, hm=hm), timeout=5) as c:
                r = await c.get(url)
            assert r.status_code == 200 and r.text == "NetWatch OK"
            # connecting to 127.0.0.1 directly would fail verification: the cert is only valid for HOST
            with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
                async with httpx.AsyncClient(verify=verify, timeout=5) as c:
                    await c.get(f"https://127.0.0.1:{port}/")
        assert seen["sni"][-2] == HOST          # the mapped request sent the original hostname as SNI
        assert seen["host"] == [f"{HOST}:{port}"]  # ... and in the Host header

    asyncio.run(body())


def test_url_monitor_and_ssl_expiry_check_use_mapping(tls_server, monkeypatch):
    async def body():
        server, port, seen = await serve(tls_server)
        monkeypatch.setenv("SSL_CERT_FILE", tls_server["ca"])  # verify_tls=True trusts the test CA
        url_checker._cert_cache.clear()
        saved = (dict(hostmap._map), hostmap.version)
        try:
            hostmap.apply({"version": 7, "entries": [{"hostname": HOST, "ip": "127.0.0.1"}]})
            mon = {"id": 1, "url": f"https://{HOST}:{port}/", "timeout_seconds": 5, "expected_status": 200,
                   "keyword": "NetWatch OK", "verify_tls": True}
            async with server:
                r = await url_checker.check(mon)
            assert r["ok"] is True and r["error"] is None and r["status_code"] == 200, r
            # SSL-expiry probe connected to the mapped IP with SNI = original hostname
            assert r["ssl_expires_at"] == tls_server["expires"].isoformat()
            assert seen["sni"].count(HOST) == 2 and seen["host"] == [f"{HOST}:{port}"]
        finally:
            hostmap._map, hostmap.version = saved
            url_checker._cert_cache.clear()

    asyncio.run(body())
