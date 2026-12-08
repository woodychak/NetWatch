FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY requirements.txt requirements-dev.txt ./
ARG DEV=0
RUN pip install --no-cache-dir -r requirements.txt && \
    if [ "$DEV" = "1" ]; then pip install --no-cache-dir -r requirements-dev.txt; fi
COPY app ./app
COPY tests ./tests
COPY pytest.ini ./
RUN useradd -u 10001 -m app
USER 10001
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
