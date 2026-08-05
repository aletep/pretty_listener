#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 || ! $1 =~ ^[0-9]+$ ]]; then
  echo "Usage: $0 MAIN_PID" >&2
  exit 2
fi

main_pid=$1
dns_servers=${PRETTY_LISTENER_ROOTLESS_DNS:-"1.1.1.1 8.8.8.8"}

for _ in $(seq 1 100); do
  descendants=("${main_pid}")
  for ((index = 0; index < ${#descendants[@]}; index++)); do
    while read -r child; do
      [[ -n ${child} ]] && descendants+=("${child}")
    done < <(pgrep -P "${descendants[index]}" || true)

    resolver="/proc/${descendants[index]}/root/etc/resolv.conf"
    if [[ -w ${resolver} ]] && grep -qx 'nameserver 10\.41\.0\.3' "${resolver}"; then
      {
        for server in ${dns_servers}; do
          printf 'nameserver %s\n' "${server}"
        done
        printf '%s\n' 'options timeout:2 attempts:2'
      } >"${resolver}"
      exit 0
    fi
  done
  sleep 0.1
done

echo "Could not find the rootless K3s resolver below PID ${main_pid}." >&2
exit 1
