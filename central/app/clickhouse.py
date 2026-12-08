"""ClickHouse access: log storage, URL-check history."""
import asyncio
import logging
from datetime import datetime
from functools import lru_cache

import clickhouse_connect

from .config import get_settings

log = logging.getLogger("netwatch.clickhouse")

LOG_COLUMNS = ["ts", "tenant_id", "site_id", "device_id", "agent_id", "source_ip", "hostname", "app_name",
               "facility", "severity", "message", "raw", "transport", "device_time"]
URL_COLUMNS = ["ts", "tenant_id", "site_id", "monitor_id", "ok", "status_code", "response_ms", "error"]

SCHEMA = [
    """
    CREATE TABLE IF NOT EXISTS logs (
        ts DateTime64(3, 'UTC'),
        tenant_id UInt32,
        site_id UInt32,
        device_id UInt32,
        agent_id UInt32,
        source_ip String,
        hostname LowCardinality(String),
        app_name LowCardinality(String),
        facility UInt8,
        severity UInt8,
        message String,
        raw String,
        transport LowCardinality(String),
        device_time String,
        INDEX idx_msg lower(message) TYPE ngrambf_v1(3, 65536, 2, 0) GRANULARITY 4,
        INDEX idx_ip source_ip TYPE bloom_filter GRANULARITY 4
    ) ENGINE = MergeTree
    PARTITION BY toYYYYMMDD(ts)
    ORDER BY (tenant_id, site_id, ts)
    TTL toDateTime(ts) + INTERVAL {max_days} DAY
    """,
    """
    CREATE TABLE IF NOT EXISTS url_checks (
        ts DateTime64(3, 'UTC'),
        tenant_id UInt32,
        site_id UInt32,
        monitor_id UInt32,
        ok UInt8,
        status_code UInt16,
        response_ms Float32,
        error String
    ) ENGINE = MergeTree
    PARTITION BY toYYYYMM(ts)
    ORDER BY (tenant_id, monitor_id, ts)
    TTL toDateTime(ts) + INTERVAL {max_days} DAY
    """,
]


@lru_cache
def client():
    s = get_settings()
    return clickhouse_connect.get_client(
        host=s.clickhouse_host, port=s.clickhouse_port, username=s.clickhouse_user,
        password=s.clickhouse_password, database=s.clickhouse_db, autogenerate_session_id=False,
    )


async def run(fn, *args, **kwargs):
    return await asyncio.to_thread(fn, *args, **kwargs)


async def init_schema() -> None:
    s = get_settings()
    if not s.clickhouse_enabled:
        return
    for attempt in range(60):
        try:
            for ddl in SCHEMA:
                await run(client().command, ddl.format(max_days=s.global_max_retention_days))
            return
        except Exception as exc:  # noqa: BLE001
            log.warning("clickhouse not ready (%s), retrying", exc)
            client.cache_clear()
            await asyncio.sleep(2)
    raise RuntimeError("clickhouse not reachable")


async def insert_logs(rows: list[list]) -> None:
    if rows and get_settings().clickhouse_enabled:
        await run(client().insert, "logs", rows, column_names=LOG_COLUMNS)


async def insert_url_checks(rows: list[list]) -> None:
    if rows and get_settings().clickhouse_enabled:
        await run(client().insert, "url_checks", rows, column_names=URL_COLUMNS)


async def query(sql: str, params: dict | None = None):
    return await run(client().query, sql, parameters=params or {})


async def command(sql: str, params: dict | None = None):
    return await run(client().command, sql, parameters=params or {})


def utc_naive(dt: datetime) -> datetime:
    """clickhouse-connect expects naive UTC or tz-aware; normalise to aware UTC."""
    from datetime import timezone

    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
