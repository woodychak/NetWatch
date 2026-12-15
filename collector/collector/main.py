"""NetWatch site collector entrypoint."""
import asyncio
import logging
import os
import signal
from collections import Counter

from . import syslog_server
from .buffer import Buffer
from .config import VERSION, Config
from .enroll import Identity, enroll
from .forwarder import Central, Forwarder
from .discovery import DiscoveryRunner
from .hostmap import hostmap
from .local_store import LocalLogStore, apply_retention
from .logmode import LogRouter
from .remote_query import RemoteQueryWorker

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("collector")


async def main() -> None:
    cfg = Config()
    cfg.validate()
    log.info("NetWatch collector %s starting (agent name %s, central %s)", VERSION, cfg.agent_name, cfg.central_url)
    buffer = Buffer(os.path.join(cfg.data_dir, "buffer.db"), cfg.buffer_max_rows)
    log.info("local buffer has %d pending rows", buffer.depth())

    stats: Counter = Counter()
    store = LocalLogStore(os.path.join(cfg.data_dir, "local_logs.db"), cfg.local_log_retention_days,
                          cfg.local_log_max_rows)
    router = LogRouter(buffer, store, stats)
    cached = Forwarder.read_cached_config(cfg)

    def retention(c: dict | None) -> None:
        # per-site retention set in central (null / older central -> env defaults); applied live
        apply_retention(store, c, cfg.local_log_retention_days, cfg.local_log_max_rows, stats)

    retention(cached)
    hostmap.apply((cached or {}).get("host_mappings"))  # before the first check runs
    hostmap.publish(stats)
    if cached:
        router.apply_config(cached)  # log mode known before the first syslog message is routed
    log.info("log mode %s; local log store has %d rows", router.mode, store.count())

    # Syslog starts before enrolment so nothing is lost while waiting for central.
    sink = syslog_server.SyslogSink(router, stats)
    servers = await syslog_server.start(sink, cfg)

    async def prune_loop():
        while True:
            await asyncio.sleep(300)
            await asyncio.to_thread(store.prune)
            stats["local_logs_stored"], stats["local_logs_pruned"] = store.count(), store.pruned

    tasks = [asyncio.create_task(sink.run()), asyncio.create_task(prune_loop())]

    ident = Identity(cfg.data_dir)
    await enroll(cfg, ident)
    central = Central(cfg, ident)

    from .pollers import Pollers  # noqa: WPS433

    pollers = Pollers(buffer, stats)

    discovery = DiscoveryRunner(central, cfg.data_dir, stats)
    discovery.apply_config(cached)

    def on_config(c: dict) -> None:
        retention(c)
        discovery.apply_config(c)  # subnets / schedule / "scan now" from central
        # centrally managed hostname -> IP overrides; applied live, in-process only (never /etc/hosts)
        hostmap.apply(c.get("host_mappings"))
        hostmap.publish(stats)
        router.apply_config(c)
        pollers.apply_config(c)

    reenrolling = asyncio.Lock()

    async def on_unknown_cert():
        if reenrolling.locked():
            return
        async with reenrolling:
            log.warning("central does not recognise our certificate - re-enrolling")
            ident.clear()
            await enroll(cfg, ident)
            await central.reload()

    fwd = Forwarder(cfg, central, buffer, stats, on_config, on_unknown_cert, router)
    if cached:
        log.info("using cached config v%s until central is reachable", cached.get("config_version"))
        pollers.apply_config(cached)

    tasks += [asyncio.create_task(fwd.upload_loop()), asyncio.create_task(fwd.heartbeat_loop()),
              asyncio.create_task(pollers.run()),
              # on-demand searches of the local store from the central UI (long-poll, outbound only)
              asyncio.create_task(RemoteQueryWorker(central, store, stats).loop()),
              asyncio.create_task(discovery.loop())]
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    log.info("shutting down; flushing syslog to local buffer")
    sink.flush()
    for t in tasks:
        t.cancel()
    for s in servers:
        s.close()
    buffer.close()
    store.close()


if __name__ == "__main__":
    asyncio.run(main())
