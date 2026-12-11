FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ARISTON_TARIFFS_DATABASE=/data/ariston.db \
    ARISTON_TARIFFS_HOST=0.0.0.0 \
    ARISTON_TARIFFS_CONFIG=/config/config.toml

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY ariston_tariffs ./ariston_tariffs

RUN useradd --uid 1000 --create-home app \
    && mkdir /data \
    && chown app:app /data

USER app
VOLUME /data
EXPOSE 8080

HEALTHCHECK --interval=60s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import urllib.request; from ariston_tariffs.config import load; urllib.request.urlopen('http://127.0.0.1:%d/healthz' % load().web_port, timeout=4)"]

CMD ["python", "-m", "ariston_tariffs", "serve"]
