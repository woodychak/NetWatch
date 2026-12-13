import os
import socket
from dataclasses import dataclass, field

VERSION = "0.2.0"
FORBIDDEN_PORTS = {514}


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


@dataclass
class Config:
    central_url: str = field(default_factory=lambda: os.environ.get("CENTRAL_URL", "https://web:8443"))
    enrollment_token: str = field(default_factory=lambda: os.environ.get("ENROLLMENT_TOKEN", ""))
    agent_name: str = field(default_factory=lambda: os.environ.get("AGENT_NAME", socket.gethostname()))
    ca_cert: str = field(default_factory=lambda: os.environ.get("CENTRAL_CA_CERT", "/certs/ca.crt"))
    data_dir: str = field(default_factory=lambda: os.environ.get("DATA_DIR", "/data"))

    syslog_udp_port: int = field(default_factory=lambda: _int("SYSLOG_UDP_PORT", 5514))
    syslog_tcp_port: int = field(default_factory=lambda: _int("SYSLOG_TCP_PORT", 5514))
    syslog_tls_port: int = field(default_factory=lambda: _int("SYSLOG_TLS_PORT", 6514))
    syslog_tls_cert: str = field(default_factory=lambda: os.environ.get("SYSLOG_TLS_CERT", "/certs/syslog.crt"))
    syslog_tls_key: str = field(default_factory=lambda: os.environ.get("SYSLOG_TLS_KEY", "/certs/syslog.key"))

    # local-only mode (upload_logs = false): raw log retention on the collector
    local_log_retention_days: int = field(default_factory=lambda: _int("LOCAL_LOG_RETENTION_DAYS", 30))
    local_log_max_rows: int = field(default_factory=lambda: _int("LOCAL_LOG_MAX_ROWS", 2_000_000))

    buffer_max_rows: int = field(default_factory=lambda: _int("BUFFER_MAX_ROWS", 1_000_000))
    batch_size: int = field(default_factory=lambda: _int("BATCH_SIZE", 500))
    flush_interval: float = field(default_factory=lambda: float(os.environ.get("FLUSH_INTERVAL", 2)))
    heartbeat_interval: float = field(default_factory=lambda: float(os.environ.get("HEARTBEAT_INTERVAL", 15)))

    def validate(self) -> None:
        for p in (self.syslog_udp_port, self.syslog_tcp_port, self.syslog_tls_port):
            if p in FORBIDDEN_PORTS:
                raise SystemExit(f"Refusing to use port {p}: development syslog must use 5514/6514, never 514.")
