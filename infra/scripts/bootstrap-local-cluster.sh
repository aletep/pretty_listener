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
"${K3S}" kubectl apply -f "${ROOT}/infra/k8s/base/namespaces.yaml"
"${K3S}" kubectl apply -f "${ROOT}/infra/k8s/dev/dependencies.yaml"

"${K3S}" kubectl -n pretty-listener-data rollout status statefulset/postgres --timeout=10m
"${K3S}" kubectl -n pretty-listener-data rollout status statefulset/kafka --timeout=10m
"${K3S}" kubectl -n pretty-listener-data rollout status statefulset/minio --timeout=10m
"${K3S}" kubectl -n pretty-listener-data rollout status deployment/redis --timeout=10m
"${K3S}" kubectl -n pretty-listener-system rollout status deployment/keycloak --timeout=10m

"${K3S}" kubectl create namespace pretty-listener-build --dry-run=client -o yaml \
  | "${K3S}" kubectl apply -f -
"${K3S}" kubectl -n pretty-listener-build delete job pretty-listener-image-build \
  --ignore-not-found
"${K3S}" kubectl apply -f "${ROOT}/infra/k8s/local/image-builder.yaml"
"${K3S}" kubectl -n pretty-listener-build wait \
  --for=condition=complete job/pretty-listener-image-build --timeout=20m

for _ in $(seq 1 120); do
  if journalctl --user -u pretty-listener-k3s.service --since=-10m --no-pager \
    | grep -q 'Imported images.*backend.tar'; then
    break
  fi
  sleep 2
done

"${K3S}" kubectl delete job pretty-listener-migrate \
  -n pretty-listener-app --ignore-not-found
"${K3S}" kubectl apply -k "${ROOT}/infra/k8s/local"
"${K3S}" kubectl -n pretty-listener-app wait \
  --for=condition=complete job/pretty-listener-migrate --timeout=10m
for deployment in pretty-listener-api pretty-listener-worker pretty-listener-outbox pretty-listener-cleanup; do
  "${K3S}" kubectl -n pretty-listener-app rollout status \
    "deployment/${deployment}" --timeout=10m
done

"${K3S}" kubectl get pods -A
"${K3S}" kubectl get ingress -A
"${ROOT}/infra/scripts/verify-local-cluster.sh"
