"""Internal CA: signs collector CSRs for mTLS. The agent's private key never leaves the collector."""
import hashlib
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from urllib.parse import unquote

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from .config import get_settings


@lru_cache
def _ca():
    s = get_settings()
    with open(s.ca_cert_path, "rb") as f:
        cert = x509.load_pem_x509_certificate(f.read())
    with open(s.ca_key_path, "rb") as f:
        key = serialization.load_pem_private_key(f.read(), password=None)
    return cert, key


def ca_pem() -> str:
    return _ca()[0].public_bytes(serialization.Encoding.PEM).decode()


def fingerprint(cert: x509.Certificate) -> str:
    return cert.fingerprint(hashes.SHA256()).hex()


def sign_csr(csr_pem: str, agent_id: int, days: int | None = None) -> tuple[str, str, str, datetime]:
    """Returns (cert_pem, sha256_fingerprint, serial_hex, not_after)."""
    csr = x509.load_pem_x509_csr(csr_pem.encode())
    if not csr.is_signature_valid:
        raise ValueError("CSR signature invalid")
    ca_cert, ca_key = _ca()
    now = datetime.now(timezone.utc)
    not_after = now + timedelta(days=days or get_settings().agent_cert_days)
    serial = x509.random_serial_number()
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "NetWatch Agents"),
            x509.NameAttribute(NameOID.COMMON_NAME, f"agent-{agent_id}"),
        ]))
        .issuer_name(ca_cert.subject)
        .public_key(csr.public_key())
        .serial_number(serial)
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(not_after)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=True, key_encipherment=True, content_commitment=False,
                                     data_encipherment=False, key_agreement=False, key_cert_sign=False,
                                     crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode(), fingerprint(cert), format(serial, "x"), not_after


def fingerprint_from_escaped_pem(escaped: str) -> str:
    """nginx $ssl_client_escaped_cert is URL-encoded PEM."""
    cert = x509.load_pem_x509_certificate(unquote(escaped).encode())
    return fingerprint(cert)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
