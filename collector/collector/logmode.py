"""Routes received syslog according to the site's effective upload_logs setting.

upload_logs = True  -> durable buffer -> central ClickHouse (original behaviour)
upload_logs = False -> local SQLite store only; keyword rules matched here, only alert events
                       (no log text) are queued for central
unknown (no config yet, first start) -> treated as local-only: privacy-first
"""
import logging

from .local_alerts import LocalAlerter
from .local_store import LocalLogStore

log = logging.getLogger("collector.logmode")


class LogRouter:
    def __init__(self, buffer, store: LocalLogStore, stats, alerter: LocalAlerter | None = None) -> None:
        self.buffer, self.store, self.stats = buffer, store, stats
        self.alerter = alerter or LocalAlerter()
        self.upload_logs: bool | None = None
        self._publish_stats()

    @property
    def mode(self) -> str:
        return "upload" if self.upload_logs else "local"

    def apply_config(self, cfg: dict) -> None:
        # a central that predates this setting sends no key: stay local-only rather than leak logs
        new = bool(cfg.get("upload_logs", False))
        self.alerter.set_rules(cfg.get("keyword_rules") or [])
        old, self.upload_logs = self.upload_logs, new
        if old != new:
            log.warning("log mode: %s (%s)", self.mode.upper(),
                        "raw logs forwarded to central" if new else
                        "raw logs kept on this collector; only status and alerts go to central")
        if not new:
            # logs queued for upload before the switch must not leave the site
            moved = self.buffer.take_kind("logs")
            if moved:
                log.warning("moved %d queued logs from the upload buffer to the local store", len(moved))
                self.keep_local(moved)
        self._publish_stats()

    def route(self, items: list[dict]) -> None:
        if not items:
            return
        if self.upload_logs:
            self.buffer.put_many("logs", items)
        else:
            self.keep_local(items)

    def keep_local(self, items: list[dict]) -> None:
        """Store raw logs locally and queue keyword alerts (metadata only) for central."""
        self.store.put_many(items)
        alerts = self.alerter.match(items) if self.upload_logs is not None else []
        if alerts:
            self.buffer.put_many("alerts", alerts)
            self.stats["local_alerts_matched"] += len(alerts)
            log.info("local keyword match: %d alert(s) queued for central", len(alerts))
        self._publish_stats()

    def _publish_stats(self) -> None:
        self.stats["log_mode"] = self.mode
        self.stats["local_logs_stored"] = self.store.count()
        self.stats["local_logs_pruned"] = self.store.pruned
