# Multi-stage image for the Cloud Run service and the ingest job (SAD Stack, ADR-001).
# Base images are pinned by digest (SAD T8); no Node toolchain reaches the runtime stage.

# Stage 1: build the web UI (node 26, matches web/.nvmrc).
FROM node:26-slim@sha256:0266f6c9d930c7e62881a56f737231ea23fc02b0e96703da0784a09032f71389 AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

# Stage 2: locked production dependencies only (no dev group).
FROM python:3.15-slim@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f AS deps
COPY --from=ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Stage 3: runtime.
FROM python:3.15-slim@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f AS runtime
# The pinned base lags Debian security fixes (trivy: libzstd1 CVE-2026-124851); upgrade in place.
RUN apt-get update && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin app
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    STATIC_DIR=/app/web/dist \
    PORT=8080
# Commit SHA reported by /health (docker build --build-arg BUILD_SHA=...).
ARG BUILD_SHA=unknown
ENV BUILD_SHA=$BUILD_SHA
COPY --from=deps /app/.venv /app/.venv
COPY archibot/ archibot/
COPY --from=web /web/dist /app/web/dist
USER 10001
# The ingest job overrides this command with: python -m archibot.ingest
# --no-access-log keeps query strings out of logs; the app prints its own metadata line.
CMD ["sh", "-c", "exec uvicorn --factory archibot.api:create_app --host 0.0.0.0 --port ${PORT} --no-access-log"]
