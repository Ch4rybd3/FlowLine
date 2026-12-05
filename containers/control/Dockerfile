# FlowLine control plane image: API, orchestrator, migrations, CLI.
# Contains NO forensic engine and never processes evidence content itself.
# Base images are pinned by digest (see docs/developer-guide/versions.md).

FROM ghcr.io/astral-sh/uv:0.13.7@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 AS uv

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /src
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --extra control --no-install-project
COPY backend ./backend
RUN uv sync --frozen --no-dev --extra control --no-editable

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
LABEL org.opencontainers.image.title="flowline-control" \
      org.opencontainers.image.description="FlowLine control plane (API, CLI)"
COPY --from=build /opt/venv /opt/venv
COPY config /etc/flowline
COPY frontend /opt/flowline/frontend
ENV PATH=/opt/venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    FLOWLINE_CONFIG_DIR=/etc/flowline \
    FLOWLINE_FRONTEND_DIR=/opt/flowline/frontend
# Default unprivileged identity; docker-compose overrides it with the host
# owner of secrets/ and data/ (FLOWLINE_UID/GID, set by install.sh).
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=4).status == 200 else 1)"]
CMD ["uvicorn", "flowline.api.app:app_factory", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-server-header", "--no-access-log"]
