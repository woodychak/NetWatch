FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY sim ./sim
RUN useradd -u 10002 -m sim
USER 10002
# SNMP 161/udp (needs net.ipv4.ip_unprivileged_port_start=0 sysctl, set in compose), Redfish 8000/tcp.
# Ports are only reachable inside the docker "simnet" network.
CMD ["python", "-m", "sim.main"]
