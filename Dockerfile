# syntax=docker/dockerfile:1
FROM python:3.15-slim

# Install uv from PyPI, pinned so the lockfile revision is understood.
RUN pip install --no-cache-dir "uv==0.13.8"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PORT=8000 \
    DATABASE_PATH=/data/app.db

WORKDIR /app

# Dependency layer: only the manifests, so source edits don't bust the cache.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY . .
RUN uv sync --frozen --no-dev

# Writable SQLite location plus a non-root runtime user.
RUN useradd --create-home --uid 10001 appuser \
    && mkdir -p /data \
    && chown -R appuser:appuser /data /app
USER appuser

EXPOSE 8000

# `python -m app` reads HOST/PORT and binds 0.0.0.0:8000 by default.
CMD ["/app/.venv/bin/python", "-m", "app"]
