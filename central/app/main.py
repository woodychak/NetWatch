import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from . import db as dbmod
from .config import get_settings
from . import clickhouse, jobs
from .routers import (agent_api, agents, alerts, assets, auth, dashboard, devices, discovery, hosts, local_logs,
                      logs, monitors, settings, tenants, users, ws)
from .migrate import migrate
from .seed import seed

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("netwatch")


async def init_db() -> None:
    for attempt in range(60):
        try:
            async with dbmod.engine.begin() as conn:
                await conn.run_sync(dbmod.Base.metadata.create_all)
                await conn.run_sync(migrate)  # additive, idempotent column migrations
            return
        except Exception as exc:  # noqa: BLE001 - wait for postgres
            log.warning("database not ready (%s), retrying", exc)
            await asyncio.sleep(2)
    raise RuntimeError("database not reachable")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    await clickhouse.init_schema()
    if get_settings().seed_demo:
        async with dbmod.SessionLocal() as session:
            await seed(session)
    tasks = jobs.start()
    yield
    for t in tasks:
        t.cancel()


def create_app() -> FastAPI:
    app = FastAPI(title="NetWatch Central API", version="0.1.0", lifespan=lifespan)
    for r in (auth, tenants, devices, users, agents, agent_api, logs, dashboard, ws, alerts, settings, monitors,
              local_logs, hosts, assets, discovery):
        app.include_router(r.router)

    @app.get("/api/health")
    async def health():
        return {"status": "ok"}

    return app


app = create_app()
