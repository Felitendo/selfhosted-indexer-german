FROM python:3.13-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=Europe/Berlin \
    DB_PATH=/data/indexer.db \
    GROUPS_FILE=/app/groups.txt

WORKDIR /app
COPY indexer/ /app/indexer/
COPY groups.txt /app/groups.txt

# /data gehört UID 1000 -> benannte Volumes übernehmen diese Rechte
RUN mkdir -p /data && chown 1000:1000 /data
USER 1000:1000
VOLUME /data
EXPOSE 8080

HEALTHCHECK --interval=60s --timeout=5s --start-period=10s \
  CMD python -c "import urllib.request,os;urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"LISTEN_PORT\",\"8080\")}/health',timeout=4)" || exit 1

CMD ["python", "-m", "indexer.api"]
