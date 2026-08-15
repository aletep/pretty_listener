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

The command runs the Alembic migration and idempotently reconciles Keycloak
clients before API startup. API docs are at <http://localhost:8000/docs>,
Keycloak at <http://localhost:8080>, and the MinIO console at
<http://localhost:9001>. All credentials in Compose are development-only.

Kubernetes manifests live in `k8s/base`; `k8s/dev` adds disposable dependency
workloads. Secret values are intentionally absent from the base and must be supplied
by the cluster secret operator or a separately managed Secret.

For the constrained 2 GiB VPN host, the separate
[`production-host/README.md`](production-host/README.md) profile uses distro
Nginx plus resource-limited Podman systemd services and no container bridge or
Kubernetes. It is intentionally a staging/demo bridge; read its limitations
before deployment because cloud transcription is not operational with its
in-memory storage and event bus.

## Rootless local Kubernetes

The `k8s/local` overlay runs a single-node K3s cluster with Traefik ingress,
PostgreSQL, Kafka, MinIO, Redis, Keycloak, API, transcription worker, outbox
publisher, and cleanup worker. Local scripts detect the primary LAN IPv4
address and render an ephemeral `pretty-listener.<ip>.nip.io` hostname; the
checked-in `.local.invalid` values are fail-closed template sentinels.

Run the one host preparation step in an interactive terminal, then install and
bootstrap the user-owned cluster:

```bash
infra/scripts/prepare-rootless-host.sh
infra/scripts/install-rootless-k3s.sh
infra/scripts/bootstrap-local-cluster.sh
infra/scripts/cluster-status.sh
infra/scripts/verify-local-cluster.sh
```

For a stable DHCP reservation or local DNS entry, pin either or both values for
all install/bootstrap/status/verify commands:

```bash
export PRETTY_LISTENER_LOCAL_IP=192.168.1.50
export PRETTY_LISTENER_LOCAL_HOST=pretty-listener.dev.example.test
infra/scripts/install-rootless-k3s.sh
infra/scripts/bootstrap-local-cluster.sh
```

`PRETTY_LISTENER_LOCAL_HOST` is a bare hostname without scheme, port, or path.
The verifier requires the application, auth, and object hostnames to resolve to
`PRETTY_LISTENER_LOCAL_IP`; a wrong DNS record therefore fails the smoke test.
Manifest rendering uses `kubectl`, then `k3s`, and finally the rootless local
binary; CI can select an explicit executable with `PRETTY_LISTENER_KUBECTL_BIN`.

The preparation step installs the rootless namespace tools plus Buildah, Skopeo,
and `fuse-overlayfs`. Bootstrap prefetches dependency images on the host, builds the
backend as an unprivileged user, imports it into K3s containerd, runs migrations,
and waits for every service rollout. The cluster is a lingering systemd user service
and starts automatically after reboot; no root-owned Docker daemon is required.

The local overlay exposes Traefik's HTTP service directly on host port `8080`.
`cluster-status.sh` prints the resolved API, frontend, admin, Keycloak, object,
and MinIO URLs. Other devices on the same LAN can use them when Wi-Fi client
isolation is disabled. If the router blocks wildcard DNS/rebinding responses,
add the printed names to local DNS or the client hosts file, all pointing to
`PRETTY_LISTENER_LOCAL_IP`. The host preparation script limits UFW port `8080`
to the local subnet. This HTTP overlay is for a trusted LAN only; do not forward
it from the router to the public internet. Reserve the chosen address in DHCP
before using the cluster as a stable LAN endpoint.

Bootstrap runs an idempotent Keycloak client reconciliation after rollout.
`start-dev --import-realm` alone imports only a missing realm and does not update
existing persistent data; reconciliation is what applies new desktop/mobile
redirect URIs and the currently rendered web origin to an existing local realm.

Build the integrated static frontend, then publish or update only its workload:

```bash
infra/scripts/deploy-local-frontend.sh
```

## Local GitLab

The workstation also has a pinned, resource-limited GitLab CE deployment for the
Pretty Listener source repository. It runs as a separate Docker service so the
single-container Omnibus installation does not add a second application stack to
K3s. Setup and operating instructions are in [`gitlab/README.md`](gitlab/README.md).
