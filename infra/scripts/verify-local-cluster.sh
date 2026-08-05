#!/usr/bin/env bash
set -euo pipefail

python3 - <<'PY'
import json
import socket
import urllib.request

opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
checks = {
    "api": "http://pretty-listener.192.168.0.237.nip.io:10080/health/ready",
    "keycloak": "http://auth.pretty-listener.192.168.0.237.nip.io:10080/realms/pretty-listener/.well-known/openid-configuration",
    "minio": "http://objects.pretty-listener.192.168.0.237.nip.io:10080/minio/health/ready",
}
for name, url in checks.items():
    with opener.open(url, timeout=10) as response:
        if response.status != 200:
            raise SystemExit(f"{name}: HTTP {response.status}")
        body = response.read()
    print(f"{name}: ok ({len(body)} bytes)")

address = socket.gethostbyname("pretty-listener.192.168.0.237.nip.io")
if address != "192.168.0.237":
    raise SystemExit(f"unexpected nip.io address: {address}")
print(json.dumps({"lan_address": address, "ingress_port": 10080}))
PY
