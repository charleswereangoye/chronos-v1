# syntax=docker/dockerfile:1

# ---- Build stage: resolve and install dependencies with uv ----
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.5.9 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Pick install groups at build time, e.g. --build-arg EXTRAS="bot models" (space-separated)
ARG EXTRAS="bot"
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev $(for e in ${EXTRAS}; do printf -- '--extra %s ' "$e"; done)

# ---- Runtime stage: only the virtualenv and the app code ----
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH" \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 chronos

COPY --from=build /app/.venv /app/.venv

# Headless Chromium shell only (smaller than full Chromium), when Playwright is installed
RUN if [ -x /app/.venv/bin/playwright ]; then \
      playwright install --with-deps --only-shell chromium \
      && rm -rf /var/lib/apt/lists/*; \
    fi

COPY --chown=chronos:chronos agents ./agents
COPY --chown=chronos:chronos core ./core
COPY --chown=chronos:chronos config ./config
COPY --chown=chronos:chronos shared ./shared
COPY --chown=chronos:chronos orchestrator ./orchestrator
COPY --chown=chronos:chronos assets ./assets
COPY --chown=chronos:chronos entrypoint.sh ./
# Runtime state lives here; mount a volume over it to keep data between runs
RUN mkdir -p data agents/social_agent/state/output agents/job_seeking/state/output agents/general_chat/state \
    && chown -R chronos:chronos agents data

USER chronos
CMD ["./entrypoint.sh"]
