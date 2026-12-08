from datetime import timedelta

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from app import pki
from app.alerting import fmt_duration
from app.models import User
from app.routers.logs import build_where
from app.schemas import MetricIn
from app.status import evaluate


def test_fmt_duration():
    assert fmt_duration(timedelta(seconds=42)) == "42s"
    assert fmt_duration(timedelta(minutes=5, seconds=3)) == "5m 3s"
    assert fmt_duration(timedelta(days=1, hours=2)) == "1d 2h 0m 0s"


def _m(**kw):
    from datetime import datetime, timezone
    return MetricIn(device_id=1, ts=datetime.now(timezone.utc), source="redfish", **kw)


def test_status_evaluate():
    assert evaluate(_m(reachable=False, error="timeout"))[0] == "down"
    assert evaluate(_m(reachable=True, data={"health": "OK"}))[0] == "up"
    st, reason = evaluate(_m(reachable=True, data={"health": "OK", "psus": [{"name": "PSU2", "health": "Critical"}]}))
    assert st == "degraded" and "PSU2" in reason


def test_viewer_log_query_is_tenant_scoped():
    viewer = User(id=2, role="viewer", tenant_id=7)
    where, params = build_where(viewer, start=None, end=None, ip="10.0.0.0/8", q="HA failover", tenant_id=None,
                                site_id=None, device_id=None, max_severity=3)
    assert "tenant_id = {scope:UInt32}" in where and params["scope"] == 7
    assert params["cidr"] == "10.0.0.0/8" and params["q0"] == "%ha%" and params["q1"] == "%failover%"
    admin = User(id=1, role="admin")
    where, params = build_where(admin, start=None, end=None, ip=None, q="100%_done", tenant_id=None,
                                site_id=None, device_id=None, max_severity=None)
    assert "scope" not in params and params["q0"] == "%100\\%\\_done%"


def test_sign_csr(tmp_path, monkeypatch):
    # throwaway CA
    ca_key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test ca")])
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    ca = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(ca_key.public_key())
          .serial_number(1).not_valid_before(now).not_valid_after(now + timedelta(days=1))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True).sign(ca_key, hashes.SHA256()))
    (tmp_path / "ca.crt").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    (tmp_path / "ca.key").write_bytes(ca_key.private_bytes(serialization.Encoding.PEM,
                                                           serialization.PrivateFormat.PKCS8,
                                                           serialization.NoEncryption()))
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ca_cert_path", str(tmp_path / "ca.crt"))
    monkeypatch.setattr(get_settings(), "ca_key_path", str(tmp_path / "ca.key"))
    pki._ca.cache_clear()
    key = ec.generate_private_key(ec.SECP256R1())
    csr = x509.CertificateSigningRequestBuilder().subject_name(
        x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "whatever")])).sign(key, hashes.SHA256())
    pem, fp, serial, _ = pki.sign_csr(csr.public_bytes(serialization.Encoding.PEM).decode(), 42)
    cert = x509.load_pem_x509_certificate(pem.encode())
    assert cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value == "agent-42"
    assert ExtendedKeyUsageOID.CLIENT_AUTH in cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert pki.fingerprint(cert) == fp
    from urllib.parse import quote
    assert pki.fingerprint_from_escaped_pem(quote(pem)) == fp
    pki._ca.cache_clear()
