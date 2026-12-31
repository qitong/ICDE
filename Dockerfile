# Stage 1: Build React SPA with same-origin relative API base
FROM node:20-bookworm-slim AS frontend-builder

WORKDIR /build/frontend

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/ ./
ENV VITE_API_BASE_URL=""
RUN npm run build

# Stage 2: Hardened non-root Python 3.11 FastAPI + SPA single-port runtime (:8613)
FROM python:3.11-slim-bookworm AS runtime

RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 icde \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin icde

WORKDIR /app

COPY backend/requirements.txt /tmp/requirements.txt
RUN python -m pip install --no-cache-dir --upgrade pip \
    && python -m pip install --no-cache-dir -r /tmp/requirements.txt \
    && rm -f /tmp/requirements.txt

COPY backend/ /app/backend/
COPY --from=frontend-builder /build/frontend/dist /app/frontend/dist
COPY deploy/spark-e420/entrypoint.sh /app/entrypoint.sh

RUN chmod +x /app/entrypoint.sh \
    && mkdir -p /data/db /data/uploads \
    && chown -R 10001:10001 /app /data

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ICDE_PORT=8613 \
    ICDE_TRIAL_MODE=1 \
    ICDE_AUTH_ENABLED=1 \
    ICDE_STATIC_DIR=/app/frontend/dist \
    ICDE_UPLOAD_DIR=/data/uploads \
    DATABASE_URL=sqlite:////data/db/icde.db \
    LLM_SECRET_KEY_FILE=/data/db/.icde_secret_key \
    ICDE_SCRIPT_TIMEOUT_SECONDS=15

USER 10001:10001
WORKDIR /app/backend

EXPOSE 8613

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os, urllib.request; port = os.environ.get('ICDE_PORT', '8613'); urllib.request.urlopen(f'http://127.0.0.1:{port}/healthz', timeout=3)"

ENTRYPOINT ["/app/entrypoint.sh"]
