#!/usr/bin/env bash
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
source "${ROOT}/infra/scripts/local-environment.sh"
pretty_listener_resolve_local_environment

for attempt in $(seq 1 30); do
  if "${ROOT}/infra/scripts/render-local-manifests.sh" \
    "${ROOT}/infra/keycloak/pretty-listener-realm.json" \
    | python3 "${ROOT}/infra/scripts/reconcile-local-keycloak.py" \
        --base-url "http://${PRETTY_LISTENER_LOCAL_AUTH_HOST}:8080"; then
    exit 0
  fi
  if ((attempt < 30)); then
    sleep 2
  fi
done
echo "Keycloak client reconciliation did not become ready in time." >&2
exit 1
