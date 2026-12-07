FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    COMPETEPULSE_HOST=0.0.0.0 \
    COMPETEPULSE_PORT=8090 \
    COMPETEPULSE_DB=/app/data/competepulse.db

WORKDIR /app

# Create non-root user and persistent data dir
RUN useradd --create-home --shell /bin/bash competepulse \
    && mkdir -p /app/data \
    && chown -R competepulse:competepulse /app

COPY --chown=competepulse:competepulse competepulse ./competepulse
COPY --chown=competepulse:competepulse app.py ./app.py

USER competepulse

EXPOSE 8090

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/api/health', timeout=3)" || exit 1

CMD ["python3", "-u", "app.py"]
