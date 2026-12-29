"""Idempotent, additive schema migrations, run at every start after ``create_all``.

``create_all`` creates missing *tables* but never alters existing ones, so columns added after a
deployment went live are added here. Every step is safe to run repeatedly and never drops data,
so ``git pull && docker compose up -d --build`` upgrades an existing pgdata volume in place.

Existing tenants are backfilled with ``upload_logs = TRUE`` so an upgrade does not silently stop
log collection for customers that were already uploading; the column default is then switched to
FALSE so tenants created afterwards are local-only (privacy-first).
"""
import logging

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

log = logging.getLogger("netwatch.migrate")

# (table, column, column DDL used when the column is first added, statements run afterwards on postgres)
COLUMNS: list[tuple[str, str, str, list[str]]] = [
    # added with DEFAULT TRUE so rows that existed before the upgrade keep uploading ...
    ("tenants", "upload_logs", "BOOLEAN NOT NULL DEFAULT TRUE",
     # ... then new tenants default to local-only
     ["ALTER TABLE tenants ALTER COLUMN upload_logs SET DEFAULT FALSE"]),
    ("sites", "upload_logs", "BOOLEAN", []),  # NULL = inherit tenant
    ("alert_events", "origin", "VARCHAR(16) NOT NULL DEFAULT 'central'", []),
    # collector local-log retention per site; NULL (all existing sites) = collector env default,
    # so the upgrade changes nothing until an admin sets a value
    ("sites", "local_log_retention_days", "INTEGER", []),
    ("sites", "local_log_max_rows", "BIGINT", []),
    # host mappings: the site_host_mappings table itself is new, so create_all creates it
    ("sites", "host_map_version", "INTEGER NOT NULL DEFAULT 0", []),
    # discovery: the site_discovery / discovered_devices tables are new (create_all); assets gets last_seen
    ("assets", "last_seen", "TIMESTAMP WITH TIME ZONE", []),
    # vendor profiles: component fault state for hardware alerts (NULL = baseline on the next poll)
    ("devices", "component_state", "JSON", []),
    # Telegram: telegram_settings / telegram_recipients are new tables (create_all); delivery result per alert
    ("alert_events", "telegram_notified_to", "JSON", []),
    ("alert_events", "telegram_error", "TEXT", []),
]

# Run once, in the same start-up that first adds the column: existing installations get the default
# "Hardware component failure" rule (new installations get it from the seed). Deleting the rule later is
# respected because the column then already exists.
ON_ADDED = {
    "devices.component_state": [
        "INSERT INTO alert_rules (tenant_id, name, rule_type, keyword, max_severity, severity, cooldown_seconds, "
        "enabled, created_at) SELECT NULL, 'Hardware component failure', 'component_health', NULL, NULL, "
        "'critical', 3600, TRUE, CURRENT_TIMESTAMP WHERE NOT EXISTS "
        "(SELECT 1 FROM alert_rules WHERE rule_type = 'component_health')",
    ],
}


def migrate(conn: Connection) -> list[str]:
    """Bring an existing schema up to date. Returns the list of columns that were added."""
    added: list[str] = []
    if conn.dialect.name == "postgresql":
        insp = inspect(conn)
        for table, column, ddl, after in COLUMNS:
            existed = column in {c["name"] for c in insp.get_columns(table)}
            # IF NOT EXISTS keeps this safe even if two API replicas start at the same time
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {ddl}"))
            for stmt in after:
                conn.execute(text(stmt))
            if not existed:
                added.append(f"{table}.{column}")
    else:  # sqlite (tests): no IF NOT EXISTS for columns, inspect first
        insp = inspect(conn)
        for table, column, ddl, _ in COLUMNS:
            if column not in {c["name"] for c in insp.get_columns(table)}:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
                added.append(f"{table}.{column}")
    for name in added:
        log.warning("schema migration: added column %s", name)
        for stmt in ON_ADDED.get(name, []):
            conn.execute(text(stmt))
    return added
