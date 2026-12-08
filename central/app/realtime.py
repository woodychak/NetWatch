"""In-process WebSocket fan-out, filtered by tenant."""
import asyncio
import json
import logging
from dataclasses import dataclass, field

from fastapi import WebSocket

log = logging.getLogger("netwatch.realtime")


@dataclass(eq=False)
class Client:
    ws: WebSocket
    tenant_scope: int | None  # None = admin, sees everything
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=500))


class Hub:
    def __init__(self) -> None:
        self.clients: set[Client] = set()

    def add(self, client: Client) -> None:
        self.clients.add(client)

    def remove(self, client: Client) -> None:
        self.clients.discard(client)

    def publish(self, event: str, data: object, tenant_id: int | None = None) -> None:
        """tenant_id=None means admin-only (global) event."""
        if not self.clients:
            return
        msg = json.dumps({"type": event, "data": data}, default=str)
        for c in list(self.clients):
            if c.tenant_scope is None or (tenant_id is not None and c.tenant_scope == tenant_id):
                try:
                    c.queue.put_nowait(msg)
                except asyncio.QueueFull:
                    log.warning("dropping slow websocket client")
                    self.remove(c)

    async def pump(self, client: Client) -> None:
        while True:
            msg = await client.queue.get()
            await client.ws.send_text(msg)


hub = Hub()
