#!/usr/bin/env bash
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
source "${ROOT}/infra/scripts/local-environment.sh"
pretty_listener_resolve_local_environment
K3S_VERSION="v1.36.1+k3s1"
K3S_SHA256="a443db3fe9820cd93617ae67e4386d87c1514c1e96ceb30f4c2791c39065653c"
BIN_DIR="${HOME}/.local/bin"
DATA_DIR="${HOME}/.local/share/pretty-listener/k3s"
CONFIG_DIR="${HOME}/.config/pretty-listener"
UNIT_DIR="${HOME}/.config/systemd/user"
LIBEXEC_DIR="${HOME}/.local/libexec/pretty-listener"

for command in fuse-overlayfs newuidmap newgidmap systemctl; do
  if ! command -v "${command}" >/dev/null; then
    echo "Missing ${command}; run infra/scripts/prepare-rootless-host.sh first." >&2
    exit 1
  fi
done
if [[ $(cat /proc/sys/net/ipv4/ip_forward) != 1 ]]; then
  echo "net.ipv4.ip_forward is disabled; run prepare-rootless-host.sh first." >&2
  exit 1
fi

mkdir -p \
  "${BIN_DIR}" \
  "${DATA_DIR}/agent/images" \
  "${CONFIG_DIR}" \
  "${UNIT_DIR}" \
  "${LIBEXEC_DIR}"
install -m 755 \
  "${ROOT}/infra/scripts/configure-rootless-dns.sh" \
  "${LIBEXEC_DIR}/configure-rootless-dns.sh"
if [[ ! -x "${BIN_DIR}/k3s" ]]; then
  url="https://github.com/k3s-io/k3s/releases/download/${K3S_VERSION/+/%2B}/k3s"
  if command -v curl >/dev/null; then
    curl -fL --retry 3 -o "${BIN_DIR}/k3s" "${url}"
  else
    wget -q -O "${BIN_DIR}/k3s" "${url}"
  fi
  chmod 755 "${BIN_DIR}/k3s"
fi
printf '%s  %s\n' "${K3S_SHA256}" "${BIN_DIR}/k3s" | sha256sum --check --status

cat >"${UNIT_DIR}/pretty-listener-k3s.service" <<EOF
[Unit]
Description=Pretty Listener rootless K3s
Documentation=https://docs.k3s.io/advanced#running-rootless-servers-experimental
After=network-online.target
Wants=network-online.target

[Service]
Type=notify
NotifyAccess=all
Delegate=yes
Environment=K3S_ROOTLESS=true
Environment=K3S_DATA_DIR=${DATA_DIR}
Environment=K3S_ROOTLESS_MTU=1500
Environment="PRETTY_LISTENER_ROOTLESS_DNS=1.1.1.1 8.8.8.8"
ExecStart=${BIN_DIR}/k3s server --rootless --snapshotter=fuse-overlayfs --write-kubeconfig=${CONFIG_DIR}/kubeconfig --write-kubeconfig-mode=600 --tls-san=${PRETTY_LISTENER_LOCAL_IP}
ExecStartPost=${LIBEXEC_DIR}/configure-rootless-dns.sh \$MAINPID
Restart=always
RestartSec=5
KillMode=mixed
LimitNOFILE=1048576

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
systemctl --user enable pretty-listener-k3s.service
systemctl --user restart pretty-listener-k3s.service

export KUBECONFIG="${CONFIG_DIR}/kubeconfig"
for _ in $(seq 1 120); do
  if "${BIN_DIR}/k3s" kubectl get node >/dev/null 2>&1; then
    "${BIN_DIR}/k3s" kubectl get node -o wide
    exit 0
  fi
  sleep 2
done

systemctl --user status pretty-listener-k3s.service --no-pager >&2
exit 1
