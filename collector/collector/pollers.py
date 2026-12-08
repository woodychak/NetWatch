"""Placeholder: device and URL pollers are added in the next module."""
import asyncio


class Pollers:
    def __init__(self, buffer, stats) -> None:
        self.buffer, self.stats = buffer, stats
        self.config: dict = {}

    def apply_config(self, cfg: dict) -> None:
        self.config = cfg

    async def run(self) -> None:
        while True:
            await asyncio.sleep(3600)
