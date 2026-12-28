# syntax=docker/dockerfile:1
FROM ghcr.io/astral-sh/uv:python3.14-bookworm-slim AS builder
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=0 UV_COMPILE_BYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends build-essential libcups2-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-default-groups --group printers --no-install-project

FROM python:3.14-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PATH="/app/.venv/bin:$PATH"
RUN apt-get update && apt-get install -y --no-install-recommends curl libcups2 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 1500 uv && useradd -m -u 1500 -g uv uv
WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY --chown=1500:1500 src /app/src
# DocsaidLab DocAligner 1.1.1 fastvit_sa24, Apache-2.0 (LICENSE-DocAligner in the scan tools).
# Download only at build time; root-owned and read-only for the service user.
ADD --checksum=sha256:7f9f5a8935b2eb22b3ee0245d34996063f54562df390d34714af2d76928695bc \
    https://github.com/DocsaidLab/DocAligner/releases/download/1.1.1/fastvit_sa24_h_e_bifpn_256_fp32.onnx \
    /app/models/printers/fastvit_sa24_h_e_bifpn_256_fp32.onnx
RUN chmod 444 /app/models/printers/*.onnx && mkdir -p /app/tmp/printers && chown -R uv:uv /app/tmp
USER uv
EXPOSE 8000
HEALTHCHECK --interval=1m --timeout=10s --retries=3 --start-period=1m --start-interval=2s \
    CMD ["curl", "-fsSI", "http://127.0.0.1:8000/openapi.json"]
# Prepared files and scan jobs are local to the worker. Use exactly one worker per instance.
CMD ["gunicorn", "--worker-class", "uvicorn.workers.UvicornWorker", "--bind", "0.0.0.0:8000", "--workers", "1", "src.printers.app:app", "--timeout", "300", "--forwarded-allow-ips=*"]
