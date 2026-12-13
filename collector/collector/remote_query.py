"""Answers on-demand searches of the local log store from the central web UI (local-only sites).

The collector stays outbound-only: it long-polls central (GET /agent/v1/log-queries, held ~25 s) and
posts the matching rows back (POST /agent/v1/log-queries/{id}/result). Central keeps them in memory
only for the duration of the UI request. Nothing is pushed unless an authorised user asked for it.
"""
import asyncio
import logging
from datetime import datetime

import httpx

log = logging.getLogger("collector.remote_query")

MAX_LIMIT = 500
POLL_WAIT = 25          # seconds central holds the long-poll
UNSUPPORTED_BACKOFF = 300


def _epoch(v) -> float | None:
    if not v:
        return None
    return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()


def run_query(store, q: dict) -> dict:
    """Execute one query against the LocalLogStore. Never raises: errors go back to central as text."""
    try:
        res = store.query(q=str(q.get("q") or ""), ip=str(q.get("ip") or ""),
                          since_seconds=(int(q["since_minutes"]) * 60) if q.get("since_minutes") else None,
                          start=_epoch(q.get("from")), end=_epoch(q.get("to")),
                          max_severity=q.get("max_severity"),
                          limit=min(max(int(q.get("limit") or 200), 1), MAX_LIMIT))
        for r in res["rows"]:
            r["ts"] = str(r["ts"] or "")[:64]
            r["source_ip"] = str(r["source_ip"] or "")[:64]
            r["hostname"] = (r["hostname"] or "")[:255]
            r["app_name"] = (r["app_name"] or "")[:128]
            r["message"] = (r["message"] or "")[:16384]
            if not (isinstance(r["severity"], int) and 0 <= r["severity"] <= 7):
                r["severity"] = None
        res["store_rows"] = store.count()
        res["oldest"] = store.oldest()
        return res
    except Exception as exc:  # bad CIDR, bad date, sqlite error ...
        log.warning("local log query failed: %s", exc)
        return {"rows": [], "total": 0, "truncated": False, "error": f"{type(exc).__name__}: {exc}"[:500]}


class RemoteQueryWorker:
    def __init__(self, central, store, stats) -> None:
        self.central, self.store, self.stats = central, store, stats

    async def poll_once(self) -> int:
        """One long-poll round. Returns the number of queries answered."""
        r = await self.central.get("/agent/v1/log-queries", params={"wait": POLL_WAIT}, timeout=POLL_WAIT + 20)
        if r.status_code == 404:
            raise NotImplementedError("central does not support remote log search yet")
        r.raise_for_status()
        queries = r.json().get("queries") or []
        for q in queries:
            res = await asyncio.to_thread(run_query, self.store, q)
            log.info("remote log search %s: %d row(s) returned to central (q=%r ip=%r)",
                     q.get("id", "?")[:8], len(res["rows"]), q.get("q", ""), q.get("ip", ""))
            pr = await self.central.post(f"/agent/v1/log-queries/{q['id']}/result", res)
            if pr.status_code == 410:
                log.info("remote log search %s expired before the answer arrived", q.get("id", "?")[:8])
            self.stats["remote_log_queries"] += 1
        return len(queries)

    async def loop(self) -> None:
        delay = 1.0
        while True:
            try:
                await self.poll_once()
                delay = 1.0
            except NotImplementedError as exc:
                log.info("%s; retrying in %d s", exc, UNSUPPORTED_BACKOFF)
                await asyncio.sleep(UNSUPPORTED_BACKOFF)
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                log.debug("log-query poll failed: %s", exc)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)
