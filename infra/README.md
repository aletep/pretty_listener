# Pretty Listener Infrastructure

This directory contains local and Kubernetes infrastructure for Keycloak,
PostgreSQL, Kafka, S3-compatible object storage, Redis, API, workers, and the
transactional outbox publisher.

The target architecture and deployment requirements are defined in
[`../backend/BACKEND_TECHNICAL_SPEC.md`](../backend/BACKEND_TECHNICAL_SPEC.md).

Start the complete local stack from the repository root:

```bash
docker compose -f infra/compose.yaml up -d --build
```

The command runs the Alembic migration before API/worker startup. API docs are at
<http://localhost:8000/docs>, Keycloak at <http://localhost:8080>, and the MinIO
console at <http://localhost:9001>. All credentials in Compose are development-only.

Kubernetes manifests live in `k8s/base`; `k8s/dev` adds disposable dependency
workloads. Secret values are intentionally absent from the base and must be supplied
by the cluster secret operator or a separately managed Secret.
