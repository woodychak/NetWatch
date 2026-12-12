"""Syslog listeners: UDP + TCP on 5514, TLS on 6514 (development). Never 514."""
import asyncio
import logging
import ssl
from collections import Counter

from .syslog_parse import FrameDecoder, parse

log = logging.getLogger("collector.syslog")


class SyslogSink:
    """Collects parsed messages in memory and flushes them in batches to the log router
    (upload buffer or local store, depending on the site's upload_logs mode)."""

    def __init__(self, router, stats: Counter, flush_every: float = 0.5) -> None:
        self.router = router
        self.pending: list[dict] = []
        self.flush_every = flush_every
        self.stats = stats

    def add(self, data: bytes, source_ip: str, transport: str) -> None:
        try:
            self.pending.append(parse(data, source_ip, transport))
            self.stats[f"syslog_{transport}"] += 1
        except Exception:  # noqa: BLE001
            self.stats["syslog_parse_errors"] += 1
            log.exception("failed to parse syslog from %s", source_ip)

    def flush(self) -> None:
        if self.pending:
            items, self.pending = self.pending, []
            self.router.route(items)

    async def run(self) -> None:
        while True:
            await asyncio.sleep(self.flush_every)
            self.flush()


class _Udp(asyncio.DatagramProtocol):
    def __init__(self, sink: SyslogSink) -> None:
        self.sink = sink

    def datagram_received(self, data: bytes, addr) -> None:
        self.sink.add(data, addr[0], "udp")


async def _handle_stream(sink: SyslogSink, transport_name: str, reader: asyncio.StreamReader,
                         writer: asyncio.StreamWriter) -> None:
    peer = writer.get_extra_info("peername") or ("?", 0)
    dec = FrameDecoder()
    try:
        while data := await reader.read(65536):
            for frame in dec.feed(data):
                sink.add(frame, peer[0], transport_name)
    except (ConnectionError, ssl.SSLError, asyncio.IncompleteReadError) as exc:
        log.debug("%s connection from %s closed: %s", transport_name, peer[0], exc)
    finally:
        if dec.buf.strip():
            sink.add(dec.buf, peer[0], transport_name)
        writer.close()


async def start(sink: SyslogSink, cfg) -> list:
    loop = asyncio.get_running_loop()
    servers = []
    udp, _ = await loop.create_datagram_endpoint(lambda: _Udp(sink), local_addr=("0.0.0.0", cfg.syslog_udp_port))
    servers.append(udp)
    tcp = await asyncio.start_server(lambda r, w: _handle_stream(sink, "tcp", r, w), "0.0.0.0", cfg.syslog_tcp_port)
    servers.append(tcp)
    log.info("syslog listening udp/%d tcp/%d", cfg.syslog_udp_port, cfg.syslog_tcp_port)
    try:
        ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(cfg.syslog_tls_cert, cfg.syslog_tls_key)
        tls = await asyncio.start_server(lambda r, w: _handle_stream(sink, "tls", r, w), "0.0.0.0",
                                         cfg.syslog_tls_port, ssl=ctx)
        servers.append(tls)
        log.info("syslog listening tls/%d", cfg.syslog_tls_port)
    except (OSError, ssl.SSLError) as exc:
        log.error("syslog TLS listener disabled: %s", exc)
    return servers
