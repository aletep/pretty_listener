FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN groupadd --gid 10001 pretty-listener \
    && useradd --uid 10001 --gid pretty-listener --home-dir /app \
        --no-create-home --shell /usr/sbin/nologin pretty-listener

WORKDIR /app
COPY backend/pyproject.toml backend/README.md backend/alembic.ini ./
COPY backend/migrations ./migrations
COPY backend/pretty_listener_backend ./pretty_listener_backend
RUN python -m pip install --upgrade pip \
    && python -m pip install .

USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "pretty_listener_backend.main:app", "--host", "0.0.0.0", "--port", "8000"]
