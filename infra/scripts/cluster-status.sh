#!/usr/bin/env bash
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
K3S="${HOME}/.local/bin/k3s"
export KUBECONFIG="${HOME}/.config/pretty-listener/kubeconfig"
source "${ROOT}/infra/scripts/local-environment.sh"
pretty_listener_resolve_local_environment

"${K3S}" kubectl get nodes -o wide
"${K3S}" kubectl get pods -A
"${K3S}" kubectl get ingress -A
printf '\nAPI:      http://%s:8080/docs\n' "${PRETTY_LISTENER_LOCAL_HOST}"
printf 'Admin:    http://%s:8080/docs\n' "${PRETTY_LISTENER_LOCAL_ADMIN_HOST}"
printf 'Keycloak: http://%s:8080\n' "${PRETTY_LISTENER_LOCAL_AUTH_HOST}"
printf 'MinIO:    http://%s:8080\n' "${PRETTY_LISTENER_LOCAL_MINIO_HOST}"
