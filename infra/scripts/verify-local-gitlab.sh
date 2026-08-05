#!/usr/bin/env bash
set -euo pipefail

lan_address=192.168.0.237
base_url="http://${lan_address}:11080"
timeout=${GITLAB_VERIFY_TIMEOUT:-30}
deadline=$((SECONDS + timeout))

until python3 - "${base_url}" <<'PY'
import sys
import urllib.request

base_url = sys.argv[1]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    with opener.open(base_url + "/users/sign_in", timeout=10) as response:
        body = response.read()
except Exception:
    raise SystemExit(1)
if response.status != 200 or len(body) < 1_000 or b"GitLab" not in body:
    raise SystemExit(1)
PY
do
  if ((SECONDS >= deadline)); then
    echo "GitLab did not become ready within ${timeout} seconds." >&2
    exit 1
  fi
  sleep 5
done

if ! ip -4 -o address show scope global | awk '{print $4}' | cut -d/ -f1 | grep -Fxq "${lan_address}"; then
  echo "GitLab LAN address is not assigned to this workstation: ${lan_address}" >&2
  exit 1
fi

printf 'GitLab: ok (%s)\n' "${base_url}"
