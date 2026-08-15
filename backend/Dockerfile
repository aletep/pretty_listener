FROM ghcr.io/astral-sh/uv:0.12.1@sha256:cf4eedcaa81655197f625739489effcbe71b61ceb1506f332c3facae5deceded AS uv

FROM python:3.11-slim@sha256:90744cff8f32887f075c47d747a173ff333e9e98801667af93c357fa9f5e28ff AS builder

WORKDIR /src
COPY --from=uv /uv /usr/local/bin/uv
COPY backend/pyproject.toml backend/README.md backend/build-constraints.txt ./
COPY backend/pretty_listener_backend ./pretty_listener_backend
RUN uv build --wheel \
        --build-constraints /src/build-constraints.txt \
        --require-hashes \
        --out-dir /dist \
        .

FROM python:3.11-slim@sha256:90744cff8f32887f075c47d747a173ff333e9e98801667af93c357fa9f5e28ff AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PATH="/app/.venv/bin:${PATH}"

RUN groupadd --gid 10001 pretty-listener \
    && useradd --uid 10001 --gid pretty-listener --home-dir /app \
        --no-create-home --shell /usr/sbin/nologin pretty-listener

WORKDIR /app
COPY --from=uv /uv /usr/local/bin/uv
COPY backend/pyproject.toml backend/README.md backend/alembic.ini ./
COPY backend/uv.lock ./
COPY backend/migrations ./migrations
COPY --from=builder /dist/*.whl /tmp/
RUN set -- /tmp/*.whl \
    && [ "$#" -eq 1 ] \
    && uv sync --locked --no-dev --no-install-project \
    && uv pip install --no-deps "$1" \
    && uv pip check --python /app/.venv/bin/python \
    && rm /usr/local/bin/uv "$1"

USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "pretty_listener_backend.main:app", "--host", "0.0.0.0", "--port", "8000"]
