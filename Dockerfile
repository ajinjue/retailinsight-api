# Production image for Google Cloud Run (step 8.1). Render does not use this file: its service
# runs on Render's native Python runtime (build log 2026-12-31).
# Base images are pinned by digest; Dependabot (docker) proposes digest and patch updates and
# stays on Python 3.12 (requires-python >=3.12,<3.13). Checked by tests/test_container.py and
# scripts/container_smoke.py (CI job "container (docker smoke)").

FROM ghcr.io/astral-sh/uv:0.13.17@sha256:8378047194bd6f361220fb1a9af9cebb3f348ae967f2c7d5997d47fc3dd64fe9 AS uv

FROM python:3.12.16-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS build
COPY --from=uv /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app
COPY pyproject.toml uv.lock ./
# Exactly the locked versions, without the dev group.
RUN uv sync --locked --no-dev --no-install-project
COPY app ./app

FROM python:3.12.16-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS runtime
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app
WORKDIR /app
# Owned by root: the app user can read the code and packages but not change them.
COPY --from=build /app/.venv /app/.venv
COPY --from=build /app/app /app/app
ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8080
USER 10001:10001
EXPOSE 8080
# One worker; Cloud Run sets $PORT. exec replaces the shell, so uvicorn is PID 1 and receives
# SIGTERM itself. --timeout-graceful-shutdown must equal GRACEFUL_SHUTDOWN_S in app/config.py.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port \"${PORT:-8080}\" --workers 1 --timeout-graceful-shutdown 4"]
