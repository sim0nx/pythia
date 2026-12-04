# syntax=docker/dockerfile:1
# pythia container image (D65): two stages on the official Python 3.13 slim image.
#   build    builds the virtual environment with uv (locked dependencies, no dev tools)
#   runtime  Python + the environment + the committed web UI build (frontend/dist, D17); runs as user pythia
#
# Build:  docker build -t pythia .      (or: podman build -t pythia .)
# Run:    see deploy/container/ (compose sample, podman quadlet units) and docs/
#
# The project root inside the image is /app: settings from the environment (PYTHIA_...) or /app/config.yaml (mounted
# read-only), the database and stored files under /app/data (mount a volume or host folder there).

ARG PYTHON_IMAGE=docker.io/library/python:3.13-slim
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.12

# --- uv binary (copied, not installed: no curl | sh) ---------------------------------------------------------------
FROM ${UV_IMAGE} AS uv

# --- build -----------------------------------------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /usr/local/bin/uv
# the image's interpreter only (no downloaded Python); the venv lives at /app/.venv and the project is installed
# editable, so the project root (config.yaml, data/, frontend/dist, alembic/) is /app
ENV UV_PYTHON=/usr/local/bin/python3 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1
WORKDIR /app
# dependencies first: this layer is reused while only the sources change
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY README.md alembic.ini ./
COPY alembic/ ./alembic/
COPY backend/ ./backend/
RUN uv sync --frozen --no-dev

# --- runtime ---------------------------------------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS runtime
# a fixed id, so host folders can be prepared for it (chown 10001:10001) and podman can map it (UserNS=keep-id)
RUN groupadd --system --gid 10001 pythia \
 && useradd --system --uid 10001 --gid pythia --home-dir /app --no-create-home --shell /usr/sbin/nologin pythia
WORKDIR /app
COPY --from=build /app /app
COPY frontend/dist/ /app/frontend/dist/
COPY deploy/container/entrypoint.sh /usr/local/bin/pythia-entrypoint
# data/ holds the SQLite database (if used) and the stored files; only it is writable
RUN install -d -o pythia -g pythia -m 0750 /app/data
ENV PATH=/app/.venv/bin:${PATH} \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    GRANIAN_WORKERS=2
USER pythia
EXPOSE 8000
VOLUME ["/app/data"]
# no proxy: HTTP(S)_PROXY set for outbound (upstream) traffic must not catch the local check
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
  CMD ["python3", "-c", "import urllib.request as r; r.build_opener(r.ProxyHandler({})).open('http://127.0.0.1:8000/healthz', timeout=4)"]
# the entrypoint migrates the database before the server starts, then runs the command; jobs (D66) run the same image
# with a pythia command instead, e.g. `docker run --rm ... pythia prune`
ENTRYPOINT ["/usr/local/bin/pythia-entrypoint"]
CMD ["granian", "--interface", "asgi", "--host", "0.0.0.0", "--port", "8000", "--loop", "uvloop", "--access-log", "backend.asgi:app"]
