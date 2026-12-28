# syntax=docker.io/docker/dockerfile-upstream:1.23.0

ARG SOURCE_DATE_EPOCH=0

###########################################################
# Builder stage. Build dependencies.
FROM ghcr.io/astral-sh/uv:python3.14-bookworm-slim AS builder

RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean \
    && echo 'Binary::apt::APT::Keep-Downloaded-Packages "true";' > /etc/apt/apt.conf.d/keep-cache \
    && apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    git

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0 \
    UV_NO_DEV=1

WORKDIR /app
COPY ./pyproject.toml ./uv.lock ./

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-install-project --no-dev --no-group printers


###########################################################
# Production stage.
FROM python:3.14-slim-bookworm AS production

ARG SOURCE_DATE_EPOCH
ARG APP_MODULE
ENV APP_MODULE=${APP_MODULE}

ARG WORKERS=1
ENV WORKERS=${WORKERS}

ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1
ENV PATH="/app/.venv/bin:$PATH"

RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean \
    && echo 'Binary::apt::APT::Keep-Downloaded-Packages "true";' > /etc/apt/apt.conf.d/keep-cache \
    && apt-get update && apt-get install --no-install-recommends -y \
    curl \
    fonts-roboto \
    libmagic1 \
    libcairo2 \
    libpango-1.0-0 \
    libpangocairo-1.0-0 \
    libgdk-pixbuf-2.0-0


RUN groupadd -g 1500 uv \
    && useradd -m -u 1500 -g uv uv \
    && find /etc/passwd /etc/group /etc/shadow /etc/gshadow /etc/subuid /etc/subgid /home/uv \
        -depth -exec touch -h -d "@${SOURCE_DATE_EPOCH}" {} +


RUN --mount=from=builder,source=/app/.venv,target=/mnt/venv \
    mkdir -p /app \
    && cp -a /mnt/venv /app/.venv \
    && chown -R 1500:1500 /app \
    && find /app -depth -exec touch -h -d "@${SOURCE_DATE_EPOCH}" {} +

COPY --chown=1500:1500 . /app

WORKDIR /app

USER uv

EXPOSE 8000
HEALTHCHECK --interval=1m --timeout=10s --retries=3 --start-period=1m --start-interval=1s \
    CMD ["curl", "-fsSI", "http://127.0.0.1:8000/openapi.json"]
CMD ["sh", "-c", "exec gunicorn --worker-class uvicorn.workers.UvicornWorker --bind 0.0.0.0:8000 --workers \"$WORKERS\" \"$APP_MODULE\" --timeout 300 --forwarded-allow-ips=*"]
