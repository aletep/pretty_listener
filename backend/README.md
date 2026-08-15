# Pretty Listener Backend

FastAPI modular monolith for Pretty Listener Cloud. The desktop application remains
fully local and does not import this package; cloud synchronization and transcription
are optional after Keycloak authentication.

## Local setup

Python 3.11 or newer is required.

The full local stack, including migrations, API, worker, cleanup worker, outbox publisher,
PostgreSQL, Kafka, MinIO, Redis, and Keycloak, starts with:

```bash
docker compose -f infra/compose.yaml up --build
```

OpenAPI is available at <http://localhost:8000/docs> and Keycloak at
<http://localhost:8080>.

For backend development, start only the dependencies and run processes directly:

```bash
python3.11 -m venv backend/.venv
backend/.venv/bin/python -m pip install -e "backend[dev]"
cp backend/.env.example backend/.env
docker compose -f infra/compose.yaml up -d postgres kafka minio minio-init redis keycloak
backend/.venv/bin/alembic -c backend/alembic.ini upgrade head
backend/.venv/bin/uvicorn pretty_listener_backend.main:app --app-dir backend --reload
```

The transcription, durable object-cleanup, and transactional outbox workers are separate
processes:

```bash
backend/.venv/bin/pretty-listener-worker
backend/.venv/bin/pretty-listener-cleanup
backend/.venv/bin/pretty-listener-outbox
```

## Quality checks

```bash
backend/.venv/bin/pytest backend/tests
backend/.venv/bin/ruff check backend
backend/.venv/bin/ruff format --check backend
backend/.venv/bin/mypy --config-file backend/pyproject.toml backend/pretty_listener_backend
```

Set `TEST_DATABASE_URL` to run the PostgreSQL integration test against an existing
disposable database. Set `RUN_TESTCONTAINERS=1` to create one with Testcontainers;
otherwise that integration test is skipped.

The default `AUTH_MODE=keycloak` is secure. Development headers are accepted only
when `AUTH_MODE=development`; use `X-Dev-User` and optionally `X-Dev-Roles` locally.
No password, refresh token, provider API key, raw voiceprint, or presigned query string
is stored in application logs or PostgreSQL.

## Desktop cloud-processing contract

All endpoints below require a Keycloak access token for audience
`pretty-listener-api`.

- `GET /v1/me` returns the existing profile fields plus safe OIDC `claims` and a
  current monthly `usage` snapshot.
- `GET /v1/me/usage` returns audio usage in bytes and summary usage in tokens,
  including `used`, `limit`, `remaining`, `available`, and the UTC billing-period
  boundary. `tokens_remaining` is a convenience alias for the summary balance.
- `POST /v1/dialogs/{dialog_id}/summary-jobs` accepts the complete transcript in one
  request and returns a persisted `SummaryRead`. Send a stable `Idempotency-Key`
  header when retrying the same request.

Example summary request:

```json
{
  "transcript": "Alice: Ship Friday.\nBob: I own the rollout checklist.",
  "source_utterance_count": 2,
  "language": "en"
}
```

The summary provider is configured with `SUMMARY_PROVIDER=openai_compatible`,
`SUMMARY_ENDPOINT_URL`, `SUMMARY_MODEL`, and `SUMMARY_API_KEY`. The adapter calls
`POST {endpoint}/chat/completions`; the full transcript is the user message. Local
development uses the deterministic `mock` adapter.

Quota failures use HTTP 429 with stable codes
`MONTHLY_AUDIO_QUOTA_EXCEEDED` or
`MONTHLY_SUMMARY_TOKEN_QUOTA_EXCEEDED`. Their `details` include the unit, usage,
remaining balance, period end, and `fallback: "local"`. Provider outages use
`SUMMARY_PROVIDER_UNAVAILABLE` (503), so desktop can offer local processing without
making cloud processing mandatory.
