#!/usr/bin/env bash
set -euo pipefail

if [[ ${EUID} -eq 0 ]]; then
  echo "Run this script as the desktop user; it invokes sudo only for host prerequisites." >&2
  exit 1
fi

sudo apt-get update
sudo apt-get install -y uidmap
printf '%s\n' 'net.ipv4.ip_forward=1' | sudo tee /etc/sysctl.d/99-pretty-listener-k3s.conf >/dev/null
sudo sysctl --system >/dev/null
sudo loginctl enable-linger "${USER}"
if command -v ufw >/dev/null; then
  sudo ufw allow from 192.168.0.0/24 to any port 10080 proto tcp
fi

echo "Rootless K3s host prerequisites are installed."
