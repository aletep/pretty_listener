#!/usr/bin/env bash
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
source "${ROOT}/infra/scripts/local-environment.sh"
pretty_listener_resolve_local_environment

python3 - <<'PY'
import json
import os
import socket
import urllib.request

lan_address = os.environ["PRETTY_LISTENER_LOCAL_IP"]
application_host = os.environ["PRETTY_LISTENER_LOCAL_HOST"]
auth_host = os.environ["PRETTY_LISTENER_LOCAL_AUTH_HOST"]
objects_host = os.environ["PRETTY_LISTENER_LOCAL_OBJECTS_HOST"]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
checks = {
    "api": f"http://{application_host}:8080/health/ready",
    "keycloak": f"http://{auth_host}:8080/realms/pretty-listener/.well-known/openid-configuration",
    "minio": f"http://{objects_host}:8080/minio/health/ready",
}
for name, url in checks.items():
    with opener.open(url, timeout=10) as response:
        if response.status != 200:
            raise SystemExit(f"{name}: HTTP {response.status}")
        body = response.read()
    print(f"{name}: ok ({len(body)} bytes) — {url}")

for host in (application_host, auth_host, objects_host):
    addresses = {
        result[4][0]
        for result in socket.getaddrinfo(host, 8080, family=socket.AF_INET)
    }
    if lan_address not in addresses:
        raise SystemExit(
            f"{host} resolves to {sorted(addresses)}, expected {lan_address}"
        )
print(
    json.dumps(
        {"lan_address": lan_address, "application_host": application_host, "ingress_port": 8080}
    )
)
PY
