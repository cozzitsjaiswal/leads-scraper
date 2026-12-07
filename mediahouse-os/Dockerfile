# Media House OS - single self-hosted container. No external service in the path.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DATA_DIR=/data \
    PREVIEWS_DIR=/data/previews \
    DATABASE_URL=sqlite:////data/mediahouse.db

WORKDIR /app

# Build deps for lxml; removed again so the final image stays small.
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential libxml2-dev libxslt1-dev curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --quiet -r requirements.txt \
    && apt-get purge -y build-essential libxml2-dev libxslt1-dev \
    && apt-get autoremove -y

COPY app ./app
COPY pytest.ini ./

RUN mkdir -p /data/previews \
    && useradd --create-home --uid 10001 mediahouse \
    && chown -R mediahouse:mediahouse /data /app
USER mediahouse

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/api/health || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
