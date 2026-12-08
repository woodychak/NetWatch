"""Sends syslog to the site collector over UDP, TCP or TLS (dev ports 5514/6514 only)."""
import asyncio
import logging
import socket
import ssl

log = logging.getLogger("sim.syslog")


class SyslogSender:
    def __init__(self, host: str, port: int, proto: str, ca_file: str | None = None) -> None:
        if port == 514:
            raise SystemExit("Port 514 is never used in development (use 5514/6514).")
        self.host, self.port, self.proto, self.ca_file = host, port, proto, ca_file
        self.queue: asyncio.Queue[str] = asyncio.Queue(maxsize=10000)
        self.sent = 0

    def send(self, line: str) -> None:
        try:
            self.queue.put_nowait(line)
        except asyncio.QueueFull:
            pass

    async def run(self) -> None:
        if self.proto == "udp":
            await self._run_udp()
        else:
            await self._run_stream()

    async def _run_udp(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        while True:
            line = await self.queue.get()
            try:
                sock.sendto(line.encode(), (self.host, self.port))
                self.sent += 1
            except OSError as exc:
                log.debug("udp send failed: %s", exc)

    async def _run_stream(self) -> None:
        ctx = None
        if self.proto == "tls":
            ctx = ssl.create_default_context(cafile=self.ca_file)
        delay = 1
        while True:
            try:
                _, writer = await asyncio.open_connection(self.host, self.port, ssl=ctx,
                                                          server_hostname=self.host if ctx else None)
                log.info("connected to %s://%s:%d", self.proto, self.host, self.port)
                delay = 1
                while True:
                    line = await self.queue.get()
                    data = line.encode()
                    writer.write(f"{len(data)} ".encode() + data)  # RFC 6587 octet counting
                    await writer.drain()
                    self.sent += 1
            except (OSError, ssl.SSLError, ConnectionError) as exc:
                log.warning("%s connection to %s:%d failed (%s); retrying", self.proto, self.host, self.port, exc)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)
