"""Schedules device polling (SNMP / Redfish) and URL checks according to the remote config."""
import asyncio
import logging
import time
from datetime import datetime, timezone

from . import redfish_poller, snmp_poller, url_checker

log = logging.getLogger("collector.pollers")


class Pollers:
    def __init__(self, buffer, stats, concurrency: int = 20) -> None:
        self.buffer, self.stats = buffer, stats
        self.devices: list[dict] = []
        self.monitors: list[dict] = []
        self.poll_interval = 30
        self.sem = asyncio.Semaphore(concurrency)
        self._next_url: dict[int, float] = {}
        self._inflight: set[int] = set()

    def apply_config(self, cfg: dict) -> None:
        self.devices = [d for d in cfg.get("devices", []) if d.get("snmp") or d.get("redfish")]
        self.monitors = cfg.get("url_monitors", [])
        self.poll_interval = int(cfg.get("poll_interval_seconds") or 30)
        ids = {m["id"] for m in self.monitors}
        self._next_url = {k: v for k, v in self._next_url.items() if k in ids}

    async def _poll_device(self, dev: dict) -> None:
        async with self.sem:
            ts = datetime.now(timezone.utc).isoformat()
            results = []
            try:
                if dev.get("snmp"):
                    results.append(("snmp", await snmp_poller.poll(dev)))
                if dev.get("redfish"):
                    results.append(("redfish", await redfish_poller.poll(dev)))
            except Exception as exc:  # noqa: BLE001
                log.exception("poll of %s failed", dev.get("name"))
                results.append(("snmp" if dev.get("snmp") else "redfish",
                                {"reachable": False, "error": f"poller error: {exc}"[:300], "data": {}}))
            for source, r in results:
                self.stats[f"poll_{source}_{'ok' if r['reachable'] else 'fail'}"] += 1
                self.buffer.put("metrics", {"device_id": dev["id"], "ts": ts, "source": source, **r})

    async def device_loop(self) -> None:
        while True:
            started = time.monotonic()
            if self.devices:
                await asyncio.gather(*(self._poll_device(d) for d in list(self.devices)))
            await asyncio.sleep(max(1.0, self.poll_interval - (time.monotonic() - started)))

    async def _check_url(self, mon: dict) -> None:
        try:
            async with self.sem:
                r = await url_checker.check(mon)
            self.stats[f"url_{'ok' if r['ok'] else 'fail'}"] += 1
            self.buffer.put("url_checks", r)
        finally:
            self._inflight.discard(mon["id"])

    async def url_loop(self) -> None:
        while True:
            now = time.monotonic()
            for mon in list(self.monitors):
                mid = mon["id"]
                if mid in self._inflight or self._next_url.get(mid, 0) > now:
                    continue
                self._next_url[mid] = now + int(mon.get("interval_seconds") or 60)
                self._inflight.add(mid)
                asyncio.create_task(self._check_url(mon))
            await asyncio.sleep(1)

    async def run(self) -> None:
        await asyncio.gather(self.device_loop(), self.url_loop())
