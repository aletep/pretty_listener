#!/usr/bin/env python3
from __future__ import annotations

import argparse
import sys

TEMPLATE_HOST = "pretty-listener.local.invalid"
RUNTIME_REQUIRED_KEYS = {"S3_BUCKET"}


def unresolved_runtime_keys(rendered: str) -> list[str]:
    unresolved: set[str] = set()
    for line in rendered.splitlines():
        key, separator, value = line.partition(":")
        normalized_key = key.strip()
        if not separator or normalized_key not in RUNTIME_REQUIRED_KEYS:
            continue
        normalized_value = value.strip().strip("'\"").lower()
        if not normalized_value or any(
            marker in normalized_value
            for marker in ("change_me", "change-me", "changeme", "example.invalid")
        ):
            unresolved.add(normalized_key)
    return sorted(unresolved)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ip", required=True)
    parser.add_argument("--host", required=True)
    args = parser.parse_args()

    rendered = sys.stdin.read()
    replacements = {
        f"admin.{TEMPLATE_HOST}": f"admin.{args.host}",
        f"auth.{TEMPLATE_HOST}": f"auth.{args.host}",
        f"objects.{TEMPLATE_HOST}": f"objects.{args.host}",
        f"minio.{TEMPLATE_HOST}": f"minio.{args.host}",
        TEMPLATE_HOST: args.host,
        "PRETTY_LISTENER_LOCAL_IP.invalid": args.ip,
    }
    for source, destination in replacements.items():
        rendered = rendered.replace(source, destination)
    if ".local.invalid" in rendered or "PRETTY_LISTENER_LOCAL_IP.invalid" in rendered:
        raise SystemExit("unresolved local-cluster manifest sentinel")
    runtime_keys = unresolved_runtime_keys(rendered)
    if runtime_keys:
        raise SystemExit(
            "unresolved local runtime placeholder: " + ", ".join(runtime_keys)
        )
    sys.stdout.write(rendered)


if __name__ == "__main__":
    main()
