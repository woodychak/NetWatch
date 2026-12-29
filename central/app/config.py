from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="NETWATCH_", extra="ignore")

    database_url: str = "postgresql+asyncpg://netwatch:netwatch-dev@postgres:5432/netwatch"

    clickhouse_host: str = "clickhouse"
    clickhouse_port: int = 8123
    clickhouse_user: str = "netwatch"
    clickhouse_password: str = "netwatch-dev"
    clickhouse_db: str = "netwatch"
    clickhouse_enabled: bool = True

    secret: str = "dev-secret-change-me"
    jwt_ttl_minutes: int = 720

    ca_cert_path: str = "/certs/ca.crt"
    ca_key_path: str = "/certs/ca.key"
    agent_cert_days: int = 365

    # Comma separated list of SMTP hosts the backend is allowed to talk to.
    # Development default locks e-mail to the local Mailpit container.
    # Empty string disables the restriction (production only).
    smtp_allowed_hosts: str = "mailpit"

    # Telegram Bot API base URL (https only). HTTPS_PROXY is honoured as usual.
    telegram_api_base: str = "https://api.telegram.org"

    seed_demo: bool = True
    # "SITE=token,SITE=token" reusable dev enrolment tokens created by the seed.
    dev_enroll_tokens: str = ""

    agent_offline_seconds: int = 60
    # how long a UI search of a local-only collector's logs waits for the collector to answer
    local_log_query_timeout: float = 15
    # consecutive failed polls before a device is declared down (avoids alerting on one lost packet)
    device_down_after_failures: int = 2
    device_stale_seconds: int = 120
    retention_interval_seconds: int = 3600
    global_max_retention_days: int = 400

    @property
    def smtp_allowlist(self) -> list[str]:
        return [h.strip().lower() for h in self.smtp_allowed_hosts.split(",") if h.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
