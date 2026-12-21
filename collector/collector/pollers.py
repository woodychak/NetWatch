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
        self._next_dev: dict[int, float] = {}
        self._dev_inflight: set[int] = set()
        self._tasks: set[asyncio.Task] = set()

    def apply_config(self, cfg: dict) -> None:
        self.devices = [d for d in cfg.get("devices", []) if d.get("snmp") or d.get("redfish")]
        self.monitors = cfg.get("url_monitors", [])
        self.poll_interval = int(cfg.get("poll_interval_seconds") or 30)
        ids = {m["id"] for m in self.monitors}
        self._next_url = {k: v for k, v in self._next_url.items() if k in ids}
        dev_ids = {d["id"] for d in self.devices}
        self._next_dev = {k: v for k, v in self._next_dev.items() if k in dev_ids}

    async def _poll_source(self, dev: dict, source: str, poll) -> None:
        """One source of one device: its own timestamp, its own error label, reported as soon as it is done
        (a slow Redfish poll neither delays nor relabels the SNMP result of the same device)."""
        ts = datetime.now(timezone.utc).isoformat()
        try:
            r = await poll(dev)
        except Exception as exc:  # noqa: BLE001
            log.exception("%s poll of %s failed", source, dev.get("name"))
            r = {"reachable": False, "error": f"{source} poller error: {exc}"[:300], "data": {}}
        self.stats[f"poll_{source}_{'ok' if r['reachable'] else 'fail'}"] += 1
        self.buffer.put("metrics", {"device_id": dev["id"], "ts": ts, "source": source, **r})

    async def _poll_device(self, dev: dict) -> None:
        # SNMP and Redfish run one after the other, never at the same time: a BMC busy answering slow Redfish
        # storage queries would otherwise make the (2 s) SNMP poll of the same device time out.
        try:
            async with self.sem:
                if dev.get("snmp"):
                    await self._poll_source(dev, "snmp", snmp_poller.poll)
                if dev.get("redfish"):
                    await self._poll_source(dev, "redfish", redfish_poller.poll)
        finally:
            self._dev_inflight.discard(dev["id"])

    def _schedule_devices(self, now: float) -> None:
        """Each device on its own poll_interval clock; a device whose previous poll is still running is skipped
        (no overlapping sessions to one BMC) and a slow device does not hold up the others."""
        for dev in list(self.devices):
            did = dev["id"]
            if did in self._dev_inflight or self._next_dev.get(did, 0) > now:
                continue
            self._next_dev[did] = now + self.poll_interval
            self._dev_inflight.add(did)
            task = asyncio.create_task(self._poll_device(dev))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def device_loop(self) -> None:
        while True:
            self._schedule_devices(time.monotonic())
            await asyncio.sleep(1)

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
