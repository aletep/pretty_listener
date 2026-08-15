#!/usr/bin/env bash
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
K3S="${HOME}/.local/bin/k3s"
export KUBECONFIG="${HOME}/.config/pretty-listener/kubeconfig"
source "${ROOT}/infra/scripts/local-environment.sh"
pretty_listener_resolve_local_environment

if [[ ! -x ${K3S} ]] || ! systemctl --user is-active --quiet pretty-listener-k3s; then
  echo "Rootless K3s is not running." >&2
  exit 1
fi

"${ROOT}/infra/scripts/build-local-frontend-image.sh"

containerd_socket=
for socket in /proc/[0-9]*/root/run/k3s/containerd/containerd.sock; do
  if [[ -S ${socket} ]] \
    && "${K3S}" ctr --address "${socket}" --namespace k8s.io images list -q >/dev/null 2>&1; then
    containerd_socket=${socket}
    break
  fi
done
if [[ -z ${containerd_socket} ]]; then
  echo "Could not find the rootless K3s containerd socket." >&2
  exit 1
fi

"${K3S}" ctr --address "${containerd_socket}" --namespace k8s.io images import \
  "${HOME}/.local/share/pretty-listener/k3s/agent/images/frontend.tar"
PRETTY_LISTENER_KUBECTL_BIN="${K3S}" "${ROOT}/infra/scripts/render-local-manifests.sh" \
  "${ROOT}/infra/k8s/local/frontend.yaml" \
  | "${K3S}" kubectl apply -f -
PRETTY_LISTENER_KUBECTL_BIN="${K3S}" "${ROOT}/infra/scripts/render-local-manifests.sh" \
  "${ROOT}/infra/k8s/local/ingress.yaml" \
  | "${K3S}" kubectl apply -f -
"${ROOT}/infra/scripts/reconcile-local-keycloak.sh"
"${K3S}" kubectl -n pretty-listener-app rollout restart deployment/pretty-listener-frontend
"${K3S}" kubectl -n pretty-listener-app rollout status \
  deployment/pretty-listener-frontend --timeout=5m

url="http://${PRETTY_LISTENER_LOCAL_HOST}:8080/healthz"
healthy=false
for _ in $(seq 1 30); do
  if NO_PROXY="${PRETTY_LISTENER_LOCAL_IP},${PRETTY_LISTENER_LOCAL_HOST}" \
    no_proxy="${PRETTY_LISTENER_LOCAL_IP},${PRETTY_LISTENER_LOCAL_HOST}" \
    wget --quiet --output-document=- "${url}"; then
    healthy=true
    break
  fi
  sleep 2
done
if [[ ${healthy} != true ]]; then
  echo "Frontend health check failed: ${url}" >&2
  exit 1
fi
echo "Frontend deployed: http://${PRETTY_LISTENER_LOCAL_HOST}:8080/"
