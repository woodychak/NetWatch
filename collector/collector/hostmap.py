"""Centrally managed hostname -> IP overrides, applied in-process to the collector's own checks.

Never touches /etc/hosts. Only the TCP *connect* target changes; the URL keeps the original hostname, so
HTTPS still sends it as SNI, verifies the certificate against it, and sends it in the Host header.
Hostnames without a central mapping resolve normally (DNS, /etc/hosts, Docker extra_hosts).
"""
import ipaddress
import logging
import threading

import httpcore
import httpx

log = logging.getLogger("collector.hostmap")


class HostMap:
    def __init__(self) -> None:
        self._map: dict[str, str] = {}
        self.version: int | None = None  # None = central sent nothing (older central): behave as before
        self._lock = threading.Lock()

    @staticmethod
    def _key(host: str) -> str:
        return (host or "").strip().lower().rstrip(".")

    def apply(self, section: dict | None) -> None:
        """Apply the ``host_mappings`` section of the central config (missing = no overrides)."""
        new: dict[str, str] = {}
        version = None
        if isinstance(section, dict):
            version = section.get("version")
            for e in section.get("entries") or []:
                try:
                    host, ip = self._key(e["hostname"]), str(ipaddress.ip_address(str(e["ip"]).strip()))
                except (KeyError, TypeError, ValueError):
                    log.warning("ignoring invalid host mapping from central: %r", e)
                    continue
                if host:
                    new.setdefault(host, ip)
        with self._lock:
            changed = new != self._map or version != self.version
            self._map, self.version = new, version
        if changed:
            log.warning("host mappings v%s applied: %d entr%s", version, len(new), "y" if len(new) == 1 else "ies")

    def lookup(self, host: str) -> str | None:
        return self._map.get(self._key(host))

    def resolve(self, host: str) -> str:
        """Mapped IP, or the host unchanged (normal resolution happens later)."""
        return self.lookup(host) or host

    def __len__(self) -> int:
        return len(self._map)

    def client_kwargs(self, verify=True) -> dict:
        return client_kwargs(verify=verify, hm=self)

    def publish(self, stats) -> None:
        stats["host_map_version"] = self.version
        stats["host_map_count"] = len(self._map)


hostmap = HostMap()


class MappedBackend(httpcore.AsyncNetworkBackend):
    """httpcore network backend that swaps the connect address for mapped hostnames.

    TLS is started afterwards by httpcore with server_hostname = the URL's host, so SNI and certificate
    hostname verification are unaffected; so is the Host header."""

    def __init__(self, inner: httpcore.AsyncNetworkBackend, hm: HostMap) -> None:
        self.inner, self.hm = inner, hm

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        target = self.hm.lookup(host) or host
        return await self.inner.connect_tcp(target, port, timeout=timeout, local_address=local_address,
                                            socket_options=socket_options)

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        return await self.inner.connect_unix_socket(path, timeout=timeout, socket_options=socket_options)

    async def sleep(self, seconds: float) -> None:
        await self.inner.sleep(seconds)


def transport(verify=True, hm: HostMap | None = None, **kwargs) -> httpx.AsyncHTTPTransport:
    """httpx transport whose connections honour the host map."""
    hm = hm or hostmap
    t = httpx.AsyncHTTPTransport(verify=verify, **kwargs)
    pool = t._pool  # httpx 0.28 / httpcore 1.0 (pinned in requirements.txt)
    pool._network_backend = MappedBackend(pool._network_backend, hm)
    return t


def client_kwargs(verify=True, hm: HostMap | None = None) -> dict:
    """kwargs for httpx.AsyncClient: the mapped transport only when mappings exist, so a collector
    without central mappings (or talking to an older central) behaves exactly as before."""
    hm = hm or hostmap
    if len(hm) == 0:
        return {"verify": verify}
    return {"transport": transport(verify=verify, hm=hm)}
