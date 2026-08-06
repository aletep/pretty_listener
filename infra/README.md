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

## Rootless local Kubernetes

The `k8s/local` overlay is configured for this workstation at `192.168.0.237`.
It runs a single-node K3s cluster with Traefik ingress, PostgreSQL, Kafka, MinIO,
Redis, Keycloak, API, transcription worker, outbox publisher, and cleanup worker.

Run the one host preparation step in an interactive terminal, then install and
bootstrap the user-owned cluster:

```bash
infra/scripts/prepare-rootless-host.sh
infra/scripts/install-rootless-k3s.sh
infra/scripts/bootstrap-local-cluster.sh
infra/scripts/cluster-status.sh
infra/scripts/verify-local-cluster.sh
```

The preparation step installs the rootless namespace tools plus Buildah, Skopeo,
and `fuse-overlayfs`. Bootstrap prefetches dependency images on the host, builds the
backend as an unprivileged user, imports it into K3s containerd, runs migrations,
and waits for every service rollout. The cluster is a lingering systemd user service
and starts automatically after reboot; no root-owned Docker daemon is required.

The local overlay exposes Traefik's HTTP service directly on host port `8080`.
Endpoints are:

- API: <http://pretty-listener.192.168.0.237.nip.io:8080/docs>
- Frontend: <http://pretty-listener.192.168.0.237.nip.io:8080/>
- Admin ingress: <http://admin.pretty-listener.192.168.0.237.nip.io:8080/docs>
- Keycloak: <http://auth.pretty-listener.192.168.0.237.nip.io:8080>
- Object API: <http://objects.pretty-listener.192.168.0.237.nip.io:8080>
- MinIO console: <http://minio.pretty-listener.192.168.0.237.nip.io:8080>

Other devices on `192.168.0.0/24` can use the same URLs when Wi-Fi client isolation
is disabled. If the router blocks wildcard DNS/rebinding responses, add these names
to its local DNS or the client hosts file, all pointing to `192.168.0.237`. The host
preparation script limits UFW port `8080` to that subnet. This HTTP overlay is for
the trusted home LAN only; do not forward it from the router to the public internet.
Reserve `192.168.0.237` for this workstation in the router's DHCP settings before
using the cluster as a stable LAN endpoint.

Build the integrated static frontend, then publish or update only its workload:

```bash
infra/scripts/deploy-local-frontend.sh
```

## Local GitLab

The workstation also has a pinned, resource-limited GitLab CE deployment for the
Pretty Listener source repository. It runs as a separate Docker service so the
single-container Omnibus installation does not add a second application stack to
K3s. Setup and operating instructions are in [`gitlab/README.md`](gitlab/README.md).
