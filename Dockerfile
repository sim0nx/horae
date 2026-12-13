# syntax=docker/dockerfile:1
# horae container image, two stages:
#   build    the virtual environment, with uv (locked dependencies with the PostgreSQL driver, no dev tools)
#   runtime  Python + the environment + the committed web UI build (frontend/dist); runs as user horae
#
# Build:  docker build -t horae .      (or: podman build -t horae .)
# Run:    see deploy/container/ and docs/install/container.md
#
# The project root inside the image is /app: settings come from the environment (HORAE_...) or from /app/config.yaml
# (mounted read-only); the SQLite database, if used, is in /app/data (mount a volume or a host folder there).

ARG PYTHON_IMAGE=docker.io/library/python:3.13-slim
ARG UV_IMAGE=ghcr.io/astral-sh/uv:latest

FROM ${UV_IMAGE} AS uv

# --- build -----------------------------------------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /usr/local/bin/uv
# only the interpreter of the image; the project is installed editable, so the project root is /app
ENV UV_PYTHON=/usr/local/bin/python3 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1
WORKDIR /app
# dependencies first: this layer is reused while only the sources change
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --extra postgresql --no-install-project
COPY README.md LICENSE alembic.ini ./
COPY alembic/ ./alembic/
COPY backend/ ./backend/
RUN uv sync --frozen --no-dev --extra postgresql

# --- runtime ---------------------------------------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS runtime
# a fixed id, so host folders can be prepared for it (chown 10001:10001) and podman can map it (UserNS=keep-id)
RUN groupadd --system --gid 10001 horae \
 && useradd --system --uid 10001 --gid horae --home-dir /app --no-create-home --shell /usr/sbin/nologin horae
WORKDIR /app
COPY --from=build /app /app
COPY frontend/dist/ /app/frontend/dist/
COPY --chmod=0755 deploy/container/entrypoint.sh /usr/local/bin/horae-entrypoint
# the only writable folder
RUN install -d -o horae -g horae -m 0750 /app/data
ENV PATH=/app/.venv/bin:${PATH} \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
USER horae
EXPOSE 8000
VOLUME ["/app/data"]
# without a proxy: HTTP(S)_PROXY set for single sign-on must not catch the local check
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
  CMD ["python3", "-c", "import urllib.request as r; r.build_opener(r.ProxyHandler({})).open('http://127.0.0.1:8000/healthz', timeout=4)"]
# migrates the database, then starts the server; jobs run the same image with another command (`horae prune`)
ENTRYPOINT ["/usr/local/bin/horae-entrypoint"]
CMD ["granian", "--interface", "asgi", "--host", "0.0.0.0", "--port", "8000", "--loop", "uvloop", "--access-log", "backend.asgi:app"]
