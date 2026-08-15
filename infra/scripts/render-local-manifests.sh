#!/usr/bin/env bash
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
source "${ROOT}/infra/scripts/local-environment.sh"
pretty_listener_resolve_local_environment

target=${1:-"${ROOT}/infra/k8s/local"}
render() {
  python3 "${ROOT}/infra/scripts/render-local-manifests.py" \
    --ip "${PRETTY_LISTENER_LOCAL_IP}" \
    --host "${PRETTY_LISTENER_LOCAL_HOST}"
}

if [[ -d ${target} ]]; then
  kubectl_bin=${PRETTY_LISTENER_KUBECTL_BIN:-}
  if [[ -z ${kubectl_bin} ]] && command -v kubectl >/dev/null 2>&1; then
    kubectl_bin=$(command -v kubectl)
  fi
  if [[ -z ${kubectl_bin} ]] && command -v k3s >/dev/null 2>&1; then
    kubectl_bin=$(command -v k3s)
  fi
  if [[ -z ${kubectl_bin} && -x ${HOME}/.local/bin/k3s ]]; then
    kubectl_bin=${HOME}/.local/bin/k3s
  fi
  if [[ -z ${kubectl_bin} || ! -x ${kubectl_bin} ]]; then
    echo "Missing kubectl/k3s; set PRETTY_LISTENER_KUBECTL_BIN to render Kustomize." >&2
    exit 1
  fi
  if [[ $(basename "${kubectl_bin}") == k3s ]]; then
    "${kubectl_bin}" kubectl kustomize "${target}" | render
  else
    "${kubectl_bin}" kustomize "${target}" | render
  fi
elif [[ -f ${target} ]]; then
  render <"${target}"
else
  echo "Local manifest input does not exist: ${target}" >&2
  exit 1
fi
