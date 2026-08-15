#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


def request_json(
    opener: urllib.request.OpenerDirector,
    url: str,
    *,
    method: str = "GET",
    token: str | None = None,
    body: dict[str, Any] | None = None,
    form: dict[str, str] | None = None,
    host_header: str | None = None,
) -> Any:
    headers: dict[str, str] = {"Accept": "application/json"}
    if host_header is not None:
        headers["Host"] = host_header
    data: bytes | None = None
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body, separators=(",", ":")).encode()
    elif form is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        data = urllib.parse.urlencode(form).encode()
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with opener.open(request, timeout=15) as response:
            payload = response.read()
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"Keycloak reconciliation failed: {method} {url}: HTTP {exc.code}") from exc
    if not payload:
        return None
    return json.loads(payload)


def require_projection(actual: Any, expected: Any, path: str) -> None:
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            raise SystemExit(f"{path}: expected an object")
        for key, value in expected.items():
            if key not in actual:
                raise SystemExit(f"{path}.{key}: missing after reconciliation")
            require_projection(actual[key], value, f"{path}.{key}")
        return
    if isinstance(expected, list):
        if not isinstance(actual, list) or len(actual) != len(expected):
            raise SystemExit(f"{path}: list mismatch after reconciliation")
        if all(not isinstance(value, (dict, list)) for value in expected):
            if sorted(actual, key=str) != sorted(expected, key=str):
                raise SystemExit(f"{path}: list values mismatch after reconciliation")
            return
        for index, value in enumerate(expected):
            require_projection(actual[index], value, f"{path}[{index}]")
        return
    if actual != expected:
        raise SystemExit(f"{path}: value mismatch after reconciliation")


def reconcile_client(
    opener: urllib.request.OpenerDirector,
    admin_url: str,
    token: str,
    expected: dict[str, Any],
    host_header: str,
) -> None:
    client_id = expected["clientId"]
    query = urllib.parse.urlencode({"clientId": client_id})
    matches = request_json(
        opener,
        f"{admin_url}/clients?{query}",
        token=token,
        host_header=host_header,
    )
    if not isinstance(matches, list) or len(matches) > 1:
        raise SystemExit(f"Keycloak contains an ambiguous number of {client_id} clients")
    if not matches:
        request_json(
            opener,
            f"{admin_url}/clients",
            method="POST",
            token=token,
            body=expected,
            host_header=host_header,
        )
    else:
        current = matches[0]
        internal_id = current.get("id")
        if not isinstance(internal_id, str) or not internal_id:
            raise SystemExit(f"Keycloak client {client_id} has no internal id")
        updated = {**current, **expected}
        if isinstance(current.get("attributes"), dict) and isinstance(
            expected.get("attributes"), dict
        ):
            updated["attributes"] = {**current["attributes"], **expected["attributes"]}
        request_json(
            opener,
            f"{admin_url}/clients/{internal_id}",
            method="PUT",
            token=token,
            body=updated,
            host_header=host_header,
        )

    matches = request_json(
        opener,
        f"{admin_url}/clients?{query}",
        token=token,
        host_header=host_header,
    )
    if not isinstance(matches, list) or len(matches) != 1:
        raise SystemExit(f"Could not resolve reconciled Keycloak client {client_id}")
    require_projection(matches[0], expected, f"Keycloak client {client_id}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--connect-url")
    parser.add_argument("--username", default="admin")
    parser.add_argument("--password", default="admin")
    args = parser.parse_args()
    realm = json.load(sys.stdin)
    realm_name = realm.get("realm")
    clients = realm.get("clients")
    if realm_name != "pretty-listener" or not isinstance(clients, list):
        raise SystemExit("Unexpected local Keycloak realm template")

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    base_url = args.base_url.rstrip("/")
    connect_url = (args.connect_url or base_url).rstrip("/")
    host_header = urllib.parse.urlsplit(base_url).netloc
    if not host_header:
        raise SystemExit("The Keycloak base URL must include a hostname")
    token_response = request_json(
        opener,
        f"{connect_url}/realms/master/protocol/openid-connect/token",
        method="POST",
        form={
            "grant_type": "password",
            "client_id": "admin-cli",
            "username": args.username,
            "password": args.password,
        },
        host_header=host_header,
    )
    token = token_response.get("access_token") if isinstance(token_response, dict) else None
    if not isinstance(token, str) or not token:
        raise SystemExit("Keycloak did not return an admin access token")
    admin_url = f"{connect_url}/admin/realms/{realm_name}"
    expected_ids = {
        "pretty-listener-api",
        "pretty-listener-desktop",
        "pretty-listener-mobile",
        "pretty-listener-web",
    }
    selected_clients = [
        client
        for client in clients
        if isinstance(client, dict) and client.get("clientId") in expected_ids
    ]
    selected = {client["clientId"]: client for client in selected_clients}
    if len(selected_clients) != len(expected_ids) or set(selected) != expected_ids:
        raise SystemExit("The realm template does not contain every required client exactly once")
    for client_id in sorted(expected_ids):
        reconcile_client(opener, admin_url, token, selected[client_id], host_header)
    print(f"Keycloak realm clients reconciled at {base_url}.")


if __name__ == "__main__":
    main()
