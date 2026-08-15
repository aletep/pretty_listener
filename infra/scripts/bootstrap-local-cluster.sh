#!/usr/bin/env bash
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
K3S="${HOME}/.local/bin/k3s"
export KUBECONFIG="${HOME}/.config/pretty-listener/kubeconfig"

if [[ ! -x ${K3S} ]] || ! systemctl --user is-active --quiet pretty-listener-k3s; then
  echo "Rootless K3s is not running; run install-rootless-k3s.sh first." >&2
  exit 1
fi

mkdir -p "${HOME}/.local/share/pretty-listener/k3s/agent/images"
"${ROOT}/infra/scripts/prefetch-local-images.sh"
"${K3S}" kubectl apply -f "${ROOT}/infra/k8s/base/namespaces.yaml"
# A completed Job's pod template is immutable. Recreate only this declarative
# lifecycle-policy Job on repeated bootstraps; MinIO data and PVCs are untouched.
"${K3S}" kubectl delete job minio-lifecycle \
  -n pretty-listener-data --ignore-not-found
PRETTY_LISTENER_KUBECTL_BIN="${K3S}" "${ROOT}/infra/scripts/render-local-manifests.sh" \
  "${ROOT}/infra/k8s/dev/dependencies.yaml" \
  | "${K3S}" kubectl apply -f -

"${K3S}" kubectl -n pretty-listener-data rollout status statefulset/postgres --timeout=10m
"${K3S}" kubectl -n pretty-listener-data rollout status statefulset/kafka --timeout=10m
"${K3S}" kubectl -n pretty-listener-data rollout status statefulset/minio --timeout=10m
"${K3S}" kubectl -n pretty-listener-data rollout status deployment/redis --timeout=10m
"${K3S}" kubectl -n pretty-listener-system rollout status deployment/keycloak --timeout=10m

"${ROOT}/infra/scripts/build-local-image.sh"

containerd_socket=
for socket in /proc/[0-9]*/root/run/k3s/containerd/containerd.sock; do
  if [[ -S ${socket} ]] \
    && "${K3S}" ctr --address "${socket}" --namespace k8s.io \
      images list -q >/dev/null 2>&1; then
    containerd_socket=${socket}
    break
  fi
done
if [[ -z ${containerd_socket} ]]; then
  echo "Could not find the rootless K3s containerd socket." >&2
  exit 1
fi
"${K3S}" ctr --address "${containerd_socket}" --namespace k8s.io \
  images import \
  "${HOME}/.local/share/pretty-listener/k3s/agent/images/backend.tar"

"${K3S}" kubectl delete job pretty-listener-migrate \
  -n pretty-listener-app --ignore-not-found
PRETTY_LISTENER_KUBECTL_BIN="${K3S}" "${ROOT}/infra/scripts/render-local-manifests.sh" \
  | "${K3S}" kubectl apply -f -
for deployment in pretty-listener-api pretty-listener-worker pretty-listener-outbox pretty-listener-cleanup; do
  "${K3S}" kubectl -n pretty-listener-app rollout restart \
    "deployment/${deployment}"
done
"${K3S}" kubectl -n pretty-listener-app wait \
  --for=condition=complete job/pretty-listener-migrate --timeout=10m
"${K3S}" kubectl -n pretty-listener-system rollout status \
  deployment/keycloak --timeout=10m
"${ROOT}/infra/scripts/reconcile-local-keycloak.sh"
for deployment in pretty-listener-api pretty-listener-worker pretty-listener-outbox pretty-listener-cleanup; do
  "${K3S}" kubectl -n pretty-listener-app rollout status \
    "deployment/${deployment}" --timeout=10m
done

"${K3S}" kubectl get pods -A
"${K3S}" kubectl get ingress -A
"${ROOT}/infra/scripts/verify-local-cluster.sh"
