#!/usr/bin/env bash
set -euo pipefail

if [[ ${EUID} -eq 0 ]]; then
  echo "Run this script as the desktop user; it invokes sudo when required." >&2
  exit 1
fi

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
COMPOSE_FILE="${ROOT}/infra/gitlab/compose.yaml"
GITLAB_HOME=${GITLAB_HOME:-/srv/pretty-listener-gitlab}
ROOT_PASSWORD_FILE="${GITLAB_HOME}/root_password"

configure_proxy_bypass() {
  local current updated

  if ! command -v gsettings >/dev/null || ! command -v python3 >/dev/null; then
    return
  fi
  if [[ $(gsettings writable org.gnome.system.proxy ignore-hosts 2>/dev/null) != true ]]; then
    return
  fi

  current=$(gsettings get org.gnome.system.proxy ignore-hosts 2>/dev/null) || return
  updated=$(python3 - "${current}" <<'PY'
import ast
import sys

raw = sys.argv[1]
if raw.startswith("@as "):
    raw = raw[4:]
hosts = ast.literal_eval(raw)
for host in ("192.168.0.0/24", "192.168.0.237", "*.192.168.0.237.nip.io"):
    if host not in hosts:
        hosts.append(host)
print(repr(hosts))
PY
  ) || return
  gsettings set org.gnome.system.proxy ignore-hosts "${updated}" ||
    echo "Warning: unable to add the LAN to the desktop proxy bypass." >&2
}

packages=()
command -v docker >/dev/null || packages+=(docker.io)
command -v git >/dev/null || packages+=(git)
if ! docker compose version >/dev/null 2>&1; then
  packages+=(docker-compose-v2)
fi
if ((${#packages[@]} > 0)); then
  sudo apt-get update
  sudo apt-get install -y "${packages[@]}"
fi

sudo systemctl enable --now docker.service
sudo install -d -m 750 \
  "${GITLAB_HOME}" \
  "${GITLAB_HOME}/config"
# GitLab services run as dedicated users and must traverse these bind-mount roots.
sudo install -d -m 755 \
  "${GITLAB_HOME}/logs" \
  "${GITLAB_HOME}/data"
if ! sudo test -s "${ROOT_PASSWORD_FILE}"; then
  root_password=$(openssl rand -base64 36 | tr -d '\n')
  printf '%s\n' "${root_password}" | sudo tee "${ROOT_PASSWORD_FILE}" >/dev/null
  unset root_password
fi
sudo chown root:root "${ROOT_PASSWORD_FILE}"
sudo chmod 600 "${ROOT_PASSWORD_FILE}"

if command -v ufw >/dev/null; then
  sudo ufw allow from 192.168.0.0/24 to any port 11080 proto tcp
  sudo ufw allow from 192.168.0.0/24 to any port 10022 proto tcp
fi
configure_proxy_bypass

sudo env "GITLAB_HOME=${GITLAB_HOME}" \
  docker compose -f "${COMPOSE_FILE}" pull
sudo env "GITLAB_HOME=${GITLAB_HOME}" \
  docker compose -f "${COMPOSE_FILE}" up -d

GITLAB_VERIFY_TIMEOUT=1800 "${ROOT}/infra/scripts/verify-local-gitlab.sh"
sudo env "GITLAB_HOME=${GITLAB_HOME}" \
  docker compose -f "${COMPOSE_FILE}" ps
printf 'GitLab root password: sudo cat %s\n' "${ROOT_PASSWORD_FILE}"
