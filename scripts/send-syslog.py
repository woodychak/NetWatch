#!/usr/bin/env python3
"""Send a test syslog message from your Mac to the local NetWatch collector (dev ports only).

  python3 scripts/send-syslog.py "PSU failure on test box"              # UDP 5514
  python3 scripts/send-syslog.py --proto tcp "HA failover test"         # TCP 5514
  python3 scripts/send-syslog.py --proto tls --severity 2 "TLS hello"   # TLS 6514
"""
import argparse
import socket
import ssl
from datetime import datetime, timezone

p = argparse.ArgumentParser()
p.add_argument("message")
p.add_argument("--proto", choices=["udp", "tcp", "tls"], default="udp")
p.add_argument("--host", default="127.0.0.1")
p.add_argument("--port", type=int)
p.add_argument("--severity", type=int, default=5, help="0=emerg .. 7=debug")
p.add_argument("--facility", type=int, default=1)
p.add_argument("--hostname", default="mac-test")
a = p.parse_args()
port = a.port or (6514 if a.proto == "tls" else 5514)
if port == 514:
    raise SystemExit("Port 514 is not used in development. Use 5514 (UDP/TCP) or 6514 (TLS).")
ts = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
msg = f"<{a.facility * 8 + a.severity}>1 {ts} {a.hostname} netwatch-test - - - {a.message}".encode()
if a.proto == "udp":
    socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(msg, (a.host, port))
else:
    s = socket.create_connection((a.host, port), timeout=5)
    if a.proto == "tls":
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # dev CA; collector cert is signed by the NetWatch dev CA
        s = ctx.wrap_socket(s, server_hostname="collector-hk")
    s.sendall(f"{len(msg)} ".encode() + msg)  # RFC 6587 octet counting
    s.close()
print(f"sent via {a.proto}://{a.host}:{port}: {msg.decode()}")
