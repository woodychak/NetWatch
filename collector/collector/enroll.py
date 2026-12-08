"""First-run enrolment: generate a key pair locally, send a CSR + token, store the signed certificate."""
import asyncio
import json
import logging
import os
import socket
import ssl

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from .config import VERSION, Config

log = logging.getLogger("collector.enroll")


class Identity:
    def __init__(self, data_dir: str) -> None:
        self.key = os.path.join(data_dir, "agent.key")
        self.cert = os.path.join(data_dir, "agent.crt")
        self.ca = os.path.join(data_dir, "central-ca.crt")
        self.meta = os.path.join(data_dir, "agent.json")

    def exists(self) -> bool:
        return all(os.path.exists(p) for p in (self.key, self.cert, self.ca, self.meta))

    def info(self) -> dict:
        with open(self.meta) as f:
            return json.load(f)

    def clear(self) -> None:
        for p in (self.cert, self.meta):
            if os.path.exists(p):
                os.remove(p)


def _make_csr(key_path: str, name: str) -> str:
    if os.path.exists(key_path):
        with open(key_path, "rb") as f:
            key = serialization.load_pem_private_key(f.read(), password=None)
    else:
        key = ec.generate_private_key(ec.SECP256R1())
        fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()))
    csr = x509.CertificateSigningRequestBuilder().subject_name(
        x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])).sign(key, hashes.SHA256())
    return csr.public_bytes(serialization.Encoding.PEM).decode()


async def enroll(cfg: Config, ident: Identity) -> dict:
    """Blocks (with retries) until enrolled. Returns agent metadata."""
    if ident.exists():
        return ident.info()
    if not cfg.enrollment_token:
        raise SystemExit("Not enrolled and ENROLLMENT_TOKEN is not set")
    csr = _make_csr(ident.key, cfg.agent_name)
    delay = 2.0
    while True:
        try:
            async with httpx.AsyncClient(base_url=cfg.central_url, verify=ssl.create_default_context(cafile=cfg.ca_cert),
                                         timeout=15) as client:
                r = await client.post("/agent/v1/enroll", json={
                    "token": cfg.enrollment_token, "csr_pem": csr, "name": cfg.agent_name,
                    "hostname": socket.gethostname(), "version": VERSION})
            if r.status_code == 200:
                data = r.json()
                with open(ident.cert, "w") as f:
                    f.write(data["cert_pem"])
                with open(ident.ca, "w") as f:
                    f.write(data["ca_pem"])
                meta = {"agent_id": data["agent_id"], "site_id": data["site_id"], "name": cfg.agent_name}
                with open(ident.meta, "w") as f:
                    json.dump(meta, f)
                log.info("enrolled as agent %s (site %s)", data["agent_id"], data["site_id"])
                return meta
            log.error("enrolment rejected (%s): %s", r.status_code, r.text[:200])
        except httpx.HTTPError as exc:
            log.warning("central not reachable for enrolment (%s); retrying in %.0fs", exc, delay)
        await asyncio.sleep(delay)
        delay = min(delay * 2, 60)
