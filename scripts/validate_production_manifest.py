from __future__ import annotations

import argparse
import ipaddress
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

_DIGEST_PINNED_IMAGE = re.compile(r"[^@\s]+@sha256:(?P<digest>[0-9a-f]{64})\Z")
_PLAINTEXT_HTTP_URL = re.compile(
    r"\bhttp:(?://|\\/\\/)[^\s,;'\"<>]+",
    flags=re.IGNORECASE,
)
_CONTAINER_FIELDS = frozenset({"containers", "initContainers"})


@dataclass(frozen=True)
class ManifestValidation:
    document_count: int
    image_count: int


class ManifestPolicyError(ValueError):
    def __init__(self, issues: Sequence[str]) -> None:
        self.issues = tuple(issues)
        super().__init__("Production manifest policy failed:\n- " + "\n- ".join(issues))


def _is_loopback_host(hostname: str) -> bool:
    normalized = hostname.rstrip(".").lower()
    if normalized == "localhost" or normalized.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(normalized)
    except ValueError:
        return False
    if address.is_loopback:
        return True
    ipv4_mapped = getattr(address, "ipv4_mapped", None)
    return bool(ipv4_mapped and ipv4_mapped.is_loopback)


def _plaintext_http_hosts(value: str) -> Iterable[str]:
    for match in _PLAINTEXT_HTTP_URL.finditer(value):
        candidate = match.group(0).replace(r"\/", "/")
        try:
            hostname = urlsplit(candidate).hostname
        except ValueError:
            hostname = None
        if hostname is None or not _is_loopback_host(hostname):
            yield hostname or "<invalid-or-missing-host>"


def _child_path(path: str, key: Any) -> str:
    if isinstance(key, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", key):
        return f"{path}.{key}"
    return f"{path}[{key!r}]"


def _resource_name(value: Mapping[Any, Any]) -> str:
    kind = value.get("kind")
    metadata = value.get("metadata")
    name = metadata.get("name") if isinstance(metadata, Mapping) else None
    if isinstance(kind, str) and isinstance(name, str):
        return f"{kind}/{name}"
    if isinstance(kind, str):
        return kind
    return "resource"


def validate_manifest_documents(documents: Iterable[Any]) -> ManifestValidation:
    issues: list[str] = []
    document_count = 0
    image_count = 0

    def walk(value: Any, path: str) -> None:
        nonlocal image_count
        if isinstance(value, Mapping):
            if value.get("apiVersion") == "v1" and value.get("kind") == "Secret":
                populated = any(
                    bool(value.get(field)) for field in ("data", "stringData")
                )
                qualifier = "populated " if populated else ""
                issues.append(
                    f"{path} ({_resource_name(value)}) is a {qualifier}core Secret; "
                    "use an external secret provider instead of rendering Secret objects"
                )

            for key, child in value.items():
                child_path = _child_path(path, key)
                if key in _CONTAINER_FIELDS:
                    if not isinstance(child, list):
                        issues.append(f"{child_path} must be a list")
                    else:
                        for index, container in enumerate(child):
                            image_path = f"{child_path}[{index}].image"
                            if not isinstance(container, Mapping):
                                issues.append(
                                    f"{child_path}[{index}] must be a mapping"
                                )
                                continue
                            image = container.get("image")
                            if not isinstance(image, str) or not image:
                                issues.append(f"{image_path} is required")
                                continue
                            image_count += 1
                            match = _DIGEST_PINNED_IMAGE.fullmatch(image)
                            if match is None or set(match.group("digest")) == {"0"}:
                                issues.append(
                                    f"{image_path} must end with "
                                    "@sha256:<64 non-zero lowercase hexadecimal characters>"
                                )
                walk(child, child_path)
            return

        if isinstance(value, list):
            for index, child in enumerate(value):
                walk(child, f"{path}[{index}]")
            return

        if isinstance(value, str):
            for hostname in _plaintext_http_hosts(value):
                issues.append(
                    f"{path} contains plaintext HTTP for non-loopback host "
                    f"{hostname!r}; production endpoints must use HTTPS"
                )

    for index, document in enumerate(documents, start=1):
        if document is None:
            continue
        document_count += 1
        path = f"document[{index}]"
        if not isinstance(document, Mapping):
            issues.append(f"{path} must be a Kubernetes object mapping")
            continue
        walk(document, path)

    if document_count == 0:
        issues.append("manifest contains no Kubernetes objects")
    if image_count == 0:
        issues.append("manifest contains no container or initContainer images")
    if issues:
        raise ManifestPolicyError(issues)
    return ManifestValidation(document_count=document_count, image_count=image_count)


def validate_manifest_text(source: str) -> ManifestValidation:
    try:
        documents = list(yaml.safe_load_all(source))
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        location = (
            f" at line {mark.line + 1}, column {mark.column + 1}"
            if mark is not None
            else ""
        )
        raise ManifestPolicyError([f"manifest is not valid YAML{location}"]) from None
    return validate_manifest_documents(documents)


def _parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate security and immutability policy for rendered production YAML."
    )
    parser.add_argument("manifest", type=Path, help="rendered multi-document YAML file")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    try:
        source = args.manifest.read_text(encoding="utf-8")
        result = validate_manifest_text(source)
    except OSError as error:
        print(
            f"production manifest policy: unable to read manifest: {error}",
            file=sys.stderr,
        )
        return 2
    except ManifestPolicyError as error:
        print(error, file=sys.stderr)
        return 2
    print(
        "production manifest policy: "
        f"{result.document_count} objects and {result.image_count} digest-pinned images checked"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
