"""Outbound-only link to central: batched upload over mTLS, heartbeat and remote config pull."""
import asyncio
import json
import logging
import os
import socket
import ssl
import time

import httpx

from .config import VERSION, Config
from .enroll import Identity

log = logging.getLogger("collector.forwarder")


class AgentRejected(Exception):
    pass


class Central:
    def __init__(self, cfg: Config, ident: Identity) -> None:
        self.cfg, self.ident = cfg, ident
        self.client = self._make()

    def _make(self) -> httpx.AsyncClient:
        ctx = ssl.create_default_context(cafile=self.ident.ca)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(self.ident.cert, self.ident.key)  # mTLS client identity
        return httpx.AsyncClient(base_url=self.cfg.central_url, verify=ctx, timeout=20)

    async def reload(self) -> None:
        await self.client.aclose()
        self.client = self._make()

    async def post(self, path: str, body: dict) -> httpx.Response:
        return await self.client.post(path, json=body)

    async def get(self, path: str, params: dict | None = None, timeout: float | None = None) -> httpx.Response:
        if timeout is None:
            return await self.client.get(path, params=params)
        return await self.client.get(path, params=params, timeout=timeout)


class Forwarder:
    def __init__(self, cfg: Config, central: Central, buffer, stats, on_config, on_unknown_cert,
                 router=None) -> None:
        self.cfg, self.central, self.buffer, self.stats = cfg, central, buffer, stats
        self.router = router  # LogRouter: decides whether raw logs may leave the site
        self.on_config, self.on_unknown_cert = on_config, on_unknown_cert
        self.config_version = 0
        self.connected: bool | None = None
        self.started = time.monotonic()
        self.config_path = os.path.join(cfg.data_dir, "config.json")

    @staticmethod
    def read_cached_config(cfg: Config) -> dict | None:
        try:
            with open(os.path.join(cfg.data_dir, "config.json")) as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def _set_connected(self, ok: bool, err: str = "") -> None:
        if ok != self.connected:
            if ok:
                log.info("connected to central; buffered rows: %d", self.buffer.depth())
            else:
                log.warning("central unreachable (%s) - buffering locally (depth %d)", err, self.buffer.depth())
        self.connected = ok
        if err:
            self.stats["last_error"] = err[:200]

    async def _check(self, r: httpx.Response) -> None:
        if r.status_code in (401, 403):
            detail = r.text[:200]
            if "Unknown agent certificate" in detail:
                await self.on_unknown_cert()
            raise AgentRejected(f"{r.status_code} {detail}")

    async def _post_batch(self, path: str, rows: list, body: dict) -> dict | None:
        """POST one batch; ack its rows on success or on a permanent 400/422 rejection."""
        r = await self.central.post(path, body)
        await self._check(r)
        if r.status_code in (400, 422):
            log.error("central rejected batch as invalid (%s): %s - dropping %d rows",
                      r.status_code, r.text[:300], len(rows))
            self.stats["rows_rejected"] += len(rows)
            await asyncio.to_thread(self.buffer.ack, [i for i, _, _ in rows])
            return None
        r.raise_for_status()
        await asyncio.to_thread(self.buffer.ack, [i for i, _, _ in rows])
        self.stats["rows_forwarded"] += len(rows)
        return r.json()

    async def upload_once(self) -> int:
        """Upload one batch from the buffer. Returns the number of rows handled."""
        rows = await asyncio.to_thread(self.buffer.peek, self.cfg.batch_size)
        if not rows:
            return 0
        alert_rows = [r for r in rows if r[1] == "alerts"]
        data_rows = [r for r in rows if r[1] != "alerts"]
        if self.router is not None and not self.router.upload_logs:
            # raced with a switch to local-only: raw logs never leave the site
            stray = [r for r in data_rows if r[1] == "logs"]
            if stray:
                await asyncio.to_thread(self.buffer.ack, [i for i, _, _ in stray])
                self.router.keep_local([p for _, _, p in stray])
                data_rows = [r for r in data_rows if r[1] != "logs"]
        if alert_rows:
            res = await self._post_batch("/agent/v1/alerts", alert_rows,
                                         {"alerts": [p for _, _, p in alert_rows]})
            if res:
                self.stats["local_alerts_sent"] += res.get("accepted", 0)
        if data_rows:
            body = {"logs": [], "metrics": [], "url_checks": []}
            for _, kind, payload in data_rows:
                body.setdefault(kind, []).append(payload)
            res = await self._post_batch("/agent/v1/ingest", data_rows, body)
            if res and res.get("logs_dropped"):
                # central says this site is local-only (defence in depth): keep the logs here instead
                log.warning("central: %s - storing them locally and refreshing config", res.get("detail", ""))
                if self.router is not None:
                    self.router.keep_local(body["logs"])
                await self.fetch_config()
        self._set_connected(True)
        return len(rows)

    async def upload_loop(self) -> None:
        delay = 1.0
        while True:
            try:
                n = await self.upload_once()
                delay = 1.0
                if n < self.cfg.batch_size:
                    await asyncio.sleep(self.cfg.flush_interval)
            except (httpx.HTTPError, AgentRejected) as exc:
                self._set_connected(False, str(exc) or type(exc).__name__)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)

    async def heartbeat_once(self) -> None:
        r = await self.central.post("/agent/v1/heartbeat", {
            "version": VERSION, "hostname": socket.gethostname(), "buffer_depth": self.buffer.depth(),
            "uptime_seconds": round(time.monotonic() - self.started, 1), "config_version": self.config_version,
            "stats": {k: v for k, v in self.stats.items()} | {"buffer_dropped": self.buffer.dropped}})
        await self._check(r)
        r.raise_for_status()
        remote_version = r.json().get("config_version", 0)
        if remote_version != self.config_version:
            await self.fetch_config()

    async def fetch_config(self) -> None:
        r = await self.central.get("/agent/v1/config")
        await self._check(r)
        r.raise_for_status()
        cfg = r.json()
        self.config_version = cfg["config_version"]
        tmp = self.config_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(cfg, f)
        os.replace(tmp, self.config_path)
        log.info("applied config v%s: %d devices, %d URL monitors, %d keyword rules, upload_logs=%s",
                 cfg["config_version"], len(cfg.get("devices", [])), len(cfg.get("url_monitors", [])),
                 len(cfg.get("keyword_rules", [])), cfg.get("upload_logs", False))
        self.on_config(cfg)

    async def heartbeat_loop(self) -> None:
        while True:
            try:
                await self.heartbeat_once()
                self._set_connected(True)
            except (httpx.HTTPError, AgentRejected, ValueError) as exc:
                self._set_connected(False, str(exc) or type(exc).__name__)
            await asyncio.sleep(self.cfg.heartbeat_interval)
