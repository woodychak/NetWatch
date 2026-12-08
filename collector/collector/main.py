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

    # Syslog starts before enrolment so nothing is lost while waiting for central.
    sink = syslog_server.SyslogSink(buffer)
    servers = await syslog_server.start(sink, cfg)
    tasks = [asyncio.create_task(sink.run())]

    ident = Identity(cfg.data_dir)
    await enroll(cfg, ident)
    central = Central(cfg, ident)

    from .pollers import Pollers  # noqa: WPS433

    pollers = Pollers(buffer, sink.stats)
    reenrolling = asyncio.Lock()

    async def on_unknown_cert():
        if reenrolling.locked():
            return
        async with reenrolling:
            log.warning("central does not recognise our certificate - re-enrolling")
            ident.clear()
            await enroll(cfg, ident)
            await central.reload()

    fwd = Forwarder(cfg, central, buffer, sink.stats, pollers.apply_config, on_unknown_cert)
    if cached := fwd.load_cached_config():
        log.info("using cached config v%s until central is reachable", cached.get("config_version"))
        pollers.apply_config(cached)

    tasks += [asyncio.create_task(fwd.upload_loop()), asyncio.create_task(fwd.heartbeat_loop()),
              asyncio.create_task(pollers.run())]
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


if __name__ == "__main__":
    asyncio.run(main())
