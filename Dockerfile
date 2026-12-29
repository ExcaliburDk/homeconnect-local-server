FROM python:3.13-slim

WORKDIR /app

# Embedded Chromium for zero-DevTools in-UI Home Connect OAuth login (dbus-x11 avoids systemd in containers)
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends chromium dbus-x11 fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

COPY . /app
RUN pip install --no-cache-dir -r /app/requirements.txt \
    && pip install --no-cache-dir --no-deps /app \
    && chmod +x /app/entrypoint.sh

RUN useradd -u 1000 -m homeconnect \
    && mkdir -p /data \
    && chown -R homeconnect:homeconnect /data
USER homeconnect

VOLUME /data
EXPOSE 5002

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://localhost:5002/health').read()" || exit 1

ENTRYPOINT ["/app/entrypoint.sh"]
