# FlowLine ingestion worker (worker_ingest): identification and safe extraction of
# archives (zip, 7z, tar, gzip/xz/bzip2) with pinned Python libraries (py7zr,
# pyzipper, python-magic) and Debian's libmagic. It contains no forensic parser
# (ADR-0014) and no control-plane dependency: it only talks to the queue.
# Extraction runs in a separate, isolated subprocess (python -I -B) with
# resource limits (ADR-0017). The versions in use are reported as provenance.

FROM ghcr.io/astral-sh/uv:0.13.7@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 AS uv

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /src
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --extra ingest --no-install-project
COPY backend ./backend
RUN uv sync --frozen --no-dev --extra ingest --no-editable

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
LABEL org.opencontainers.image.title="flowline-worker-ingest" \
      org.opencontainers.image.description="FlowLine ingestion worker (identification, safe extraction, no parser)"
RUN apt-get update \
    && apt-get install -y --no-install-recommends libmagic1 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /opt/venv /opt/venv
COPY config /etc/flowline
# Mount points (the root filesystem is read-only at runtime).
RUN mkdir -p /data/store/evidence /data/staging/worker_ingest /run/flowline-secrets
ENV PATH=/opt/venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    FLOWLINE_CONFIG_DIR=/etc/flowline
USER 10001:10001
CMD ["flowline-worker"]
