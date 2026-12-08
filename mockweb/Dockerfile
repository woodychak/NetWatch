FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY mockweb ./mockweb
RUN useradd -u 10003 -m web
USER 10003
EXPOSE 8081 8082 8443 8444 8090
CMD ["python", "-m", "mockweb.main"]
