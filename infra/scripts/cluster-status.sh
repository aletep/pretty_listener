#!/usr/bin/env bash
set -euo pipefail

K3S="${HOME}/.local/bin/k3s"
export KUBECONFIG="${HOME}/.config/pretty-listener/kubeconfig"

"${K3S}" kubectl get nodes -o wide
"${K3S}" kubectl get pods -A
"${K3S}" kubectl get ingress -A
printf '\nAPI:      http://pretty-listener.192.168.0.237.nip.io:10080/docs\n'
printf 'Admin:    http://admin.pretty-listener.192.168.0.237.nip.io:10080/docs\n'
printf 'Keycloak: http://auth.pretty-listener.192.168.0.237.nip.io:10080\n'
printf 'MinIO:    http://minio.pretty-listener.192.168.0.237.nip.io:10080\n'
