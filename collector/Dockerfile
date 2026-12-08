FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY requirements.txt requirements-dev.txt ./
ARG DEV=0
RUN pip install --no-cache-dir -r requirements.txt && \
    if [ "$DEV" = "1" ]; then pip install --no-cache-dir -r requirements-dev.txt; fi
COPY collector ./collector
COPY tests ./tests
RUN useradd -u 10001 -m app && mkdir -p /data && chown 10001:10001 /data
USER 10001
VOLUME /data
# Development syslog ports. Port 514 is intentionally never used.
EXPOSE 5514/udp 5514/tcp 6514/tcp
CMD ["python", "-m", "collector.main"]
