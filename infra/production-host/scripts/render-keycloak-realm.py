#!/usr/bin/env python3
"""Apply the small public-host overlay to the canonical Keycloak realm."""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path
from typing import Any


def load_object(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise SystemExit(f"{path}: expected a JSON object")
    return value


def render_realm(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    realm_name = overlay.get("realm")
    if realm_name != base.get("realm") or realm_name != "pretty-listener":
        raise SystemExit(
            "The realm overlay does not target the canonical pretty-listener realm"
        )

    result = copy.deepcopy(base)
    realm_overrides = overlay.get("realmOverrides", {})
    if not isinstance(realm_overrides, dict):
        raise SystemExit("realmOverrides must be a JSON object")
    allowed_realm_overrides = {
        "sslRequired",
        "bruteForceProtected",
        "permanentLockout",
        "failureFactor",
        "waitIncrementSeconds",
        "quickLoginCheckMilliSeconds",
        "minimumQuickLoginWaitSeconds",
        "maxFailureWaitSeconds",
        "maxDeltaTimeSeconds",
    }
    unexpected = set(realm_overrides) - allowed_realm_overrides
    if unexpected:
        raise SystemExit(
            f"Unsupported realm override(s): {', '.join(sorted(unexpected))}"
        )
    for name in ("bruteForceProtected", "permanentLockout"):
        value = realm_overrides.get(name)
        if value is not None and not isinstance(value, bool):
            raise SystemExit(f"{name} must be a boolean")
    for name in (
        "failureFactor",
        "waitIncrementSeconds",
        "quickLoginCheckMilliSeconds",
        "minimumQuickLoginWaitSeconds",
        "maxFailureWaitSeconds",
        "maxDeltaTimeSeconds",
    ):
        value = realm_overrides.get(name)
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, int) or value < 0
        ):
            raise SystemExit(f"{name} must be a non-negative integer")
    if realm_overrides.get("failureFactor", 1) < 1:
        raise SystemExit("failureFactor must be at least 1")
    result.update(realm_overrides)

    clients = result.get("clients")
    client_overrides = overlay.get("clientOverrides", [])
    if not isinstance(clients, list) or not isinstance(client_overrides, list):
        raise SystemExit("The canonical clients and clientOverrides must be arrays")
    clients_by_id = {
        client.get("clientId"): client
        for client in clients
        if isinstance(client, dict) and isinstance(client.get("clientId"), str)
    }
    for override in client_overrides:
        if not isinstance(override, dict) or not isinstance(
            override.get("clientId"), str
        ):
            raise SystemExit("Every client override must contain a string clientId")
        client_id = override["clientId"]
        client = clients_by_id.get(client_id)
        if client is None:
            raise SystemExit(f"Unknown Keycloak client in overlay: {client_id}")
        allowed_client_overrides = {"clientId", "redirectUris", "webOrigins"}
        unexpected = set(override) - allowed_client_overrides
        if unexpected:
            raise SystemExit(
                f"Unsupported override(s) for {client_id}: {', '.join(sorted(unexpected))}"
            )
        for name in ("redirectUris", "webOrigins"):
            if name in override:
                values = override[name]
                if not isinstance(values, list) or not all(
                    isinstance(value, str) and value for value in values
                ):
                    raise SystemExit(
                        f"{client_id}.{name} must be a non-empty string array"
                    )
                client[name] = values
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--overlay", type=Path, required=True)
    args = parser.parse_args()
    rendered = render_realm(load_object(args.base), load_object(args.overlay))
    json.dump(rendered, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
