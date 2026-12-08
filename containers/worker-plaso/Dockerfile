# FlowLine Plaso worker (worker_plaso), ADR-0019. Built FROM the official Plaso
# image, pinned by digest: log2timeline.py, psort.py and pinfo.py run with the
# system Python of that image, unchanged. The FlowLine worker runtime runs in its
# own virtual environment with a separate, uv-managed CPython 3.12 (pinned), so
# the two never share packages. No control-plane dependency: it only talks to
# the queue. The image reference is reported with the engine version.

ARG PLASO_IMAGE=log2timeline/plaso:20261027@sha256:3de91dfa0dd6885bf76f8a0c14ba4ce48e174e2acab97157aa0bbabe5a2d108e

FROM ghcr.io/astral-sh/uv:0.13.7@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 AS uv

FROM ${PLASO_IMAGE} AS build
USER root
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_INSTALL_DIR=/opt/python \
    UV_PYTHON_PREFERENCE=only-managed UV_PROJECT_ENVIRONMENT=/opt/venv
RUN uv python install 3.12.16
WORKDIR /src
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --python 3.12.16 --no-install-project
COPY backend ./backend
RUN uv sync --frozen --no-dev --python 3.12.16 --no-editable

FROM ${PLASO_IMAGE}
ARG PLASO_IMAGE
LABEL org.opencontainers.image.title="flowline-worker-plaso" \
      org.opencontainers.image.description="FlowLine Plaso worker (official Plaso tools, unchanged)" \
      org.opencontainers.image.base.name="${PLASO_IMAGE}"
USER root
COPY --from=build /opt/python /opt/python
COPY --from=build /opt/venv /opt/venv
COPY config /etc/flowline
# Mount points (the root filesystem is read-only at runtime); tools must exist.
RUN mkdir -p /data/store/evidence /data/store/extracted /data/staging/worker_plaso \
    && test -x /usr/bin/log2timeline.py && test -x /usr/bin/psort.py && test -x /usr/bin/pinfo.py \
    && /opt/venv/bin/python -c "import flowline.plaso.run"
ENV PATH=/opt/venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    FLOWLINE_CONFIG_DIR=/etc/flowline FLOWLINE_PLASO_IMAGE=${PLASO_IMAGE}
USER 10001:10001
ENTRYPOINT []
CMD ["flowline-worker"]
