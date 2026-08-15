#!/usr/bin/env python3
"""Download, authenticate, and safely unpack a release publication bundle."""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import stat
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath
from typing import BinaryIO
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    OpenerDirector,
    Request,
    build_opener,
)

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

AUTHORIZATION_ENV = "PRETTY_LISTENER_RELEASE_BUNDLE_AUTHORIZATION"
DEFAULT_MAX_DOWNLOAD_BYTES = 16 * 1024 * 1024 * 1024
DEFAULT_MAX_EXTRACTED_BYTES = 32 * 1024 * 1024 * 1024
DEFAULT_MAX_MEMBERS = 10_000
DESKTOP_SIGNATURE_NAME = "desktop-release-manifest.json.sig"
DESKTOP_PUBLIC_KEY_NAME = "desktop-release-public-key.pem"
PINNED_DESKTOP_PUBLIC_KEY_PATH = (
    Path(__file__).resolve().parents[1]
    / "release"
    / "keys"
    / "linux-ed25519-public.pem"
)
SHA256_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")
SEMVER_PATTERN = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
ENVIRONMENT_NAME_PATTERN = re.compile(r"^[A-Z_][A-Z0-9_]*$")
ALLOWED_TOP_LEVEL_DIRECTORIES = frozenset({"android", "desktop"})


class ReleaseBundleError(RuntimeError):
    """A fail-closed release bundle validation error."""


class SecureRedirectHandler(HTTPRedirectHandler):
    """Allow HTTPS redirects without leaking credentials across origins."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved_url = urljoin(req.full_url, newurl)
        validate_https_url(resolved_url)
        redirected = super().redirect_request(
            req,
            fp,
            code,
            msg,
            headers,
            resolved_url,
        )
        if redirected is None:
            return None
        if _url_origin(req.full_url) != _url_origin(resolved_url):
            redirected.remove_header("Authorization")
            redirected.headers.pop("Authorization", None)
            redirected.unredirected_hdrs.pop("Authorization", None)
        return redirected


def validate_https_url(value: str) -> str:
    """Return a valid credential-free HTTPS URL or raise."""

    if any(ord(character) <= 0x20 or ord(character) == 0x7F for character in value):
        raise ReleaseBundleError("release bundle URL contains invalid characters")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as error:
        raise ReleaseBundleError("release bundle URL is invalid") from error
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ReleaseBundleError("release bundle URL must use HTTPS")
    if parsed.username is not None or parsed.password is not None:
        raise ReleaseBundleError("release bundle URL must not contain credentials")
    if parsed.fragment:
        raise ReleaseBundleError("release bundle URL must not contain a fragment")
    if port is not None and not (1 <= port <= 65535):
        raise ReleaseBundleError("release bundle URL has an invalid port")
    return value


def validate_sha256(value: str) -> str:
    """Normalize an exact SHA-256 digest."""

    if not SHA256_PATTERN.fullmatch(value):
        raise ReleaseBundleError("release bundle SHA-256 must be 64 hexadecimal digits")
    return value.lower()


def validate_authorization(value: str | None) -> str | None:
    """Validate an optional HTTP Authorization header without exposing it."""

    if value is None or value == "":
        return None
    if value != value.strip() or any(
        ord(character) < 0x20 or ord(character) == 0x7F for character in value
    ):
        raise ReleaseBundleError("release bundle Authorization value is invalid")
    return value


def download_bundle(
    *,
    url: str,
    expected_sha256: str,
    destination: Path,
    authorization: str | None = None,
    max_bytes: int = DEFAULT_MAX_DOWNLOAD_BYTES,
    timeout_seconds: float = 120.0,
    opener: OpenerDirector | None = None,
) -> int:
    """Download a bundle and verify the digest while streaming it to disk."""

    validate_https_url(url)
    expected_digest = validate_sha256(expected_sha256)
    authorization = validate_authorization(authorization)
    if max_bytes <= 0:
        raise ReleaseBundleError("maximum download size must be positive")
    if timeout_seconds <= 0:
        raise ReleaseBundleError("download timeout must be positive")

    request = Request(
        url,
        headers={"User-Agent": "Pretty-Listener-release-publisher/1"},
        method="GET",
    )
    if authorization is not None:
        request.add_header("Authorization", authorization)
    client = opener or build_opener(SecureRedirectHandler())
    digest = hashlib.sha256()
    downloaded = 0
    try:
        with client.open(request, timeout=timeout_seconds) as response:
            content_length = response.headers.get("Content-Length")
            if content_length is not None:
                try:
                    declared_size = int(content_length)
                except ValueError as error:
                    raise ReleaseBundleError(
                        "release bundle server returned an invalid Content-Length"
                    ) from error
                if declared_size < 0 or declared_size > max_bytes:
                    raise ReleaseBundleError(
                        "release bundle exceeds the download size limit"
                    )
            with destination.open("xb") as output:
                while chunk := response.read(1024 * 1024):
                    downloaded += len(chunk)
                    if downloaded > max_bytes:
                        raise ReleaseBundleError(
                            "release bundle exceeds the download size limit"
                        )
                    digest.update(chunk)
                    output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
    except HTTPError as error:
        raise ReleaseBundleError(
            f"release bundle download failed with HTTP status {error.code}"
        ) from error
    except URLError as error:
        raise ReleaseBundleError("release bundle download failed") from error
    except OSError as error:
        raise ReleaseBundleError("release bundle could not be stored") from error

    if downloaded == 0:
        raise ReleaseBundleError("release bundle download was empty")
    if not hmac.compare_digest(digest.hexdigest(), expected_digest):
        raise ReleaseBundleError("release bundle SHA-256 mismatch")
    return downloaded


def safe_extract_bundle(
    archive_path: Path,
    destination: Path,
    *,
    max_extracted_bytes: int = DEFAULT_MAX_EXTRACTED_BYTES,
    max_members: int = DEFAULT_MAX_MEMBERS,
) -> None:
    """Extract regular files/directories only, without trusting tar paths."""

    if max_extracted_bytes <= 0 or max_members <= 0:
        raise ReleaseBundleError("release bundle extraction limits must be positive")
    destination.mkdir(mode=0o700)
    try:
        with tarfile.open(archive_path, mode="r:*") as archive:
            members: list[tarfile.TarInfo] = []
            for member in archive:
                members.append(member)
                if len(members) > max_members:
                    raise ReleaseBundleError(
                        "release bundle exceeds the member count limit"
                    )
            validated = _validate_members(
                members,
                max_extracted_bytes=max_extracted_bytes,
                max_members=max_members,
            )
            for relative_path, member in validated:
                target = destination.joinpath(*relative_path.parts)
                if member.isdir():
                    target.mkdir(mode=0o700, parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                source = archive.extractfile(member)
                if source is None:
                    raise ReleaseBundleError(
                        f"release bundle member could not be read: {relative_path}"
                    )
                _copy_exact_file(source, target, member.size)
    except (tarfile.TarError, EOFError) as error:
        raise ReleaseBundleError("release bundle is not a valid tar archive") from error


def validate_bundle_layout(
    root: Path,
    *,
    trusted_public_key_path: Path = PINNED_DESKTOP_PUBLIC_KEY_PATH,
) -> None:
    """Validate the signed Android/Linux publication input layout and hashes."""

    apk_path = root / "android" / "app-release.apk"
    android_metadata_path = root / "android" / "output-metadata.json"
    desktop_manifest_path = root / "desktop" / "release-manifest.json"
    desktop_signature_path = root / "desktop" / DESKTOP_SIGNATURE_NAME
    desktop_public_key_path = root / "desktop" / DESKTOP_PUBLIC_KEY_NAME
    for path in (
        apk_path,
        android_metadata_path,
        desktop_manifest_path,
        desktop_signature_path,
        desktop_public_key_path,
    ):
        if path.is_symlink() or not path.is_file() or path.stat().st_size <= 0:
            raise ReleaseBundleError(
                f"release bundle is missing required file: {path.relative_to(root)}"
            )

    android_metadata = _read_json_object(
        android_metadata_path, "Android output metadata"
    )
    if android_metadata.get("variantName") != "release":
        raise ReleaseBundleError(
            "Android output metadata is not for the release variant"
        )

    manifest_bytes, public_key_sha256 = _verify_desktop_manifest_signature(
        manifest_path=desktop_manifest_path,
        signature_path=desktop_signature_path,
        bundled_public_key_path=desktop_public_key_path,
        trusted_public_key_path=trusted_public_key_path,
    )
    manifest = _parse_json_object(manifest_bytes, "desktop release manifest")
    version = manifest.get("version")
    revision = manifest.get("source_revision")
    if (
        manifest.get("schema_version") != 1
        or manifest.get("application") != "Pretty Listener"
        or manifest.get("signed") is not True
        or not isinstance(version, str)
        or not SEMVER_PATTERN.fullmatch(version)
        or not isinstance(revision, str)
        or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", revision)
    ):
        raise ReleaseBundleError("desktop release manifest identity is invalid")
    expected_signing = {
        "method": "ed25519",
        "public_key_file": DESKTOP_PUBLIC_KEY_NAME,
        "public_key_sha256": public_key_sha256,
        "signature_file": DESKTOP_SIGNATURE_NAME,
        "signature_encoding": "base64",
    }
    if manifest.get("signing") != expected_signing:
        raise ReleaseBundleError("desktop release manifest signing metadata is invalid")
    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, list):
        raise ReleaseBundleError("desktop release manifest artifacts are invalid")
    artifacts_by_name: dict[str, dict[str, object]] = {}
    for entry in artifacts:
        if not isinstance(entry, dict):
            raise ReleaseBundleError("desktop release manifest artifacts are invalid")
        name = entry.get("name")
        if (
            not isinstance(name, str)
            or not name
            or PurePosixPath(name).name != name
            or "\\" in name
            or name in artifacts_by_name
        ):
            raise ReleaseBundleError("desktop release manifest artifacts are invalid")
        artifacts_by_name[name] = entry
    required_names = (
        f"pretty-listener_{version}_amd64.deb",
        f"PrettyListener-{version}-x86_64.AppImage",
    )
    for name in required_names:
        entry = artifacts_by_name.get(name)
        path = root / "desktop" / name
        if not isinstance(entry, dict) or not path.is_file():
            raise ReleaseBundleError(
                f"release bundle is missing desktop artifact: {name}"
            )
        size = entry.get("size_bytes")
        digest = entry.get("sha256")
        if (
            isinstance(size, bool)
            or not isinstance(size, int)
            or size <= 0
            or path.stat().st_size != size
            or not isinstance(digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or not hmac.compare_digest(_sha256_file(path), digest)
        ):
            raise ReleaseBundleError(
                f"desktop release manifest does not authenticate artifact: {name}"
            )


def fetch_release_bundle(
    *,
    url: str,
    expected_sha256: str,
    output: Path,
    authorization: str | None = None,
    max_download_bytes: int = DEFAULT_MAX_DOWNLOAD_BYTES,
    max_extracted_bytes: int = DEFAULT_MAX_EXTRACTED_BYTES,
    max_members: int = DEFAULT_MAX_MEMBERS,
    timeout_seconds: float = 120.0,
    opener: OpenerDirector | None = None,
    trusted_public_key_path: Path = PINNED_DESKTOP_PUBLIC_KEY_PATH,
) -> None:
    """Fetch and atomically install a validated release bundle."""

    output = output.absolute()
    if output.exists() or output.is_symlink():
        raise ReleaseBundleError("release bundle output path must not already exist")
    if not output.parent.is_dir():
        raise ReleaseBundleError("release bundle output parent must exist")

    with tempfile.TemporaryDirectory(
        prefix=".pretty-listener-release-fetch-",
        dir=output.parent,
    ) as temporary:
        temporary_root = Path(temporary)
        archive_path = temporary_root / "release-bundle.tar"
        extracted_path = temporary_root / "extracted"
        download_bundle(
            url=url,
            expected_sha256=expected_sha256,
            destination=archive_path,
            authorization=authorization,
            max_bytes=max_download_bytes,
            timeout_seconds=timeout_seconds,
            opener=opener,
        )
        safe_extract_bundle(
            archive_path,
            extracted_path,
            max_extracted_bytes=max_extracted_bytes,
            max_members=max_members,
        )
        validate_bundle_layout(
            extracted_path,
            trusted_public_key_path=trusted_public_key_path,
        )
        extracted_path.rename(output)


def _validate_members(
    members: list[tarfile.TarInfo],
    *,
    max_extracted_bytes: int,
    max_members: int,
) -> list[tuple[PurePosixPath, tarfile.TarInfo]]:
    if not members or len(members) > max_members:
        raise ReleaseBundleError("release bundle member count is invalid")
    validated: list[tuple[PurePosixPath, tarfile.TarInfo]] = []
    by_name: dict[str, tarfile.TarInfo] = {}
    extracted_bytes = 0
    for member in members:
        relative_path = _validate_member_path(member)
        canonical_name = relative_path.as_posix()
        if canonical_name in by_name:
            raise ReleaseBundleError(
                f"release bundle contains duplicate path: {canonical_name}"
            )
        if not member.isdir() and not member.isreg():
            raise ReleaseBundleError(
                f"release bundle contains a link or special file: {canonical_name}"
            )
        if member.isreg():
            if member.size < 0:
                raise ReleaseBundleError(
                    f"release bundle member has an invalid size: {canonical_name}"
                )
            extracted_bytes += member.size
            if extracted_bytes > max_extracted_bytes:
                raise ReleaseBundleError(
                    "release bundle exceeds the extracted size limit"
                )
        by_name[canonical_name] = member
        validated.append((relative_path, member))

    for relative_path, _member in validated:
        for parent in relative_path.parents:
            if parent == PurePosixPath("."):
                continue
            existing = by_name.get(parent.as_posix())
            if existing is not None and existing.isreg():
                raise ReleaseBundleError(
                    f"release bundle file shadows a directory: {parent}"
                )
    return validated


def _validate_member_path(member: tarfile.TarInfo) -> PurePosixPath:
    name = member.name
    if (
        not name
        or len(name) > 1024
        or "\\" in name
        or any(ord(character) < 0x20 or ord(character) == 0x7F for character in name)
    ):
        raise ReleaseBundleError("release bundle contains an invalid member path")
    normalized_name = name[:-1] if member.isdir() and name.endswith("/") else name
    parts = normalized_name.split("/")
    if (
        normalized_name.startswith("/")
        or any(part in {"", ".", ".."} for part in parts)
        or parts[0] not in ALLOWED_TOP_LEVEL_DIRECTORIES
    ):
        raise ReleaseBundleError(f"release bundle contains an unsafe path: {name}")
    path = PurePosixPath(*parts)
    if len(path.parts) == 1 and member.isreg():
        raise ReleaseBundleError(f"release bundle contains an unsafe path: {name}")
    return path


def _copy_exact_file(source: BinaryIO, target: Path, expected_size: int) -> None:
    remaining = expected_size
    try:
        with target.open("xb") as output:
            while remaining:
                chunk = source.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise ReleaseBundleError(
                        f"release bundle member is truncated: {target.name}"
                    )
                output.write(chunk)
                remaining -= len(chunk)
            output.flush()
            os.fsync(output.fileno())
        target.chmod(stat.S_IRUSR | stat.S_IWUSR)
    finally:
        source.close()


def _read_json_object(path: Path, label: str) -> dict[str, object]:
    if path.stat().st_size > 16 * 1024 * 1024:
        raise ReleaseBundleError(f"{label} is too large")
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise ReleaseBundleError(f"{label} is invalid") from error
    return _parse_json_object(raw, label)


def _parse_json_object(raw: bytes, label: str) -> dict[str, object]:
    if len(raw) > 16 * 1024 * 1024:
        raise ReleaseBundleError(f"{label} is too large")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ReleaseBundleError(f"{label} is invalid") from error
    if not isinstance(value, dict):
        raise ReleaseBundleError(f"{label} is invalid")
    return value


def _verify_desktop_manifest_signature(
    *,
    manifest_path: Path,
    signature_path: Path,
    bundled_public_key_path: Path,
    trusted_public_key_path: Path,
) -> tuple[bytes, str]:
    if (
        trusted_public_key_path.is_symlink()
        or not trusted_public_key_path.is_file()
        or trusted_public_key_path.stat().st_size <= 0
    ):
        raise ReleaseBundleError("pinned desktop release public key is missing")
    try:
        manifest_size = manifest_path.stat().st_size
        signature_size = signature_path.stat().st_size
        bundled_public_key_size = bundled_public_key_path.stat().st_size
        trusted_public_key_size = trusted_public_key_path.stat().st_size
    except OSError as error:
        raise ReleaseBundleError(
            "desktop release signature inputs could not be inspected"
        ) from error
    if manifest_size > 16 * 1024 * 1024:
        raise ReleaseBundleError("desktop release manifest is too large")
    if (
        signature_size > 1024
        or bundled_public_key_size > 16 * 1024
        or trusted_public_key_size > 16 * 1024
    ):
        raise ReleaseBundleError("desktop release signature inputs are invalid")
    try:
        manifest = manifest_path.read_bytes()
        encoded_signature = signature_path.read_bytes()
        bundled_public_key = bundled_public_key_path.read_bytes()
        trusted_public_key = trusted_public_key_path.read_bytes()
    except OSError as error:
        raise ReleaseBundleError(
            "desktop release signature inputs could not be read"
        ) from error
    if (
        len(manifest) != manifest_size
        or len(encoded_signature) != signature_size
        or len(bundled_public_key) != bundled_public_key_size
        or len(trusted_public_key) != trusted_public_key_size
    ):
        raise ReleaseBundleError("desktop release signature inputs are invalid")
    if not hmac.compare_digest(bundled_public_key, trusted_public_key):
        raise ReleaseBundleError(
            "desktop release public key does not match the pinned repository key"
        )

    try:
        public_key = serialization.load_pem_public_key(trusted_public_key)
    except (TypeError, ValueError, UnsupportedAlgorithm) as error:
        raise ReleaseBundleError(
            "pinned desktop release public key is invalid"
        ) from error
    if not isinstance(public_key, Ed25519PublicKey):
        raise ReleaseBundleError("pinned desktop release public key is not Ed25519")
    canonical_public_key = public_key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    if not hmac.compare_digest(trusted_public_key, canonical_public_key):
        raise ReleaseBundleError(
            "pinned desktop release public key PEM is not canonical"
        )

    try:
        signature_text = encoded_signature.decode("ascii")
        canonical_signature = signature_text.removesuffix("\n")
        signature = base64.b64decode(canonical_signature, validate=True)
    except (UnicodeDecodeError, binascii.Error, ValueError) as error:
        raise ReleaseBundleError(
            "desktop release signature encoding is invalid"
        ) from error
    if (
        len(signature) != 64
        or signature_text != f"{canonical_signature}\n"
        or base64.b64encode(signature).decode("ascii") != canonical_signature
    ):
        raise ReleaseBundleError(
            "desktop release signature is not canonical base64 Ed25519"
        )
    try:
        public_key.verify(signature, manifest)
    except InvalidSignature as error:
        raise ReleaseBundleError(
            "desktop release manifest signature is invalid"
        ) from error
    return manifest, hashlib.sha256(trusted_public_key).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _url_origin(value: str) -> tuple[str, str, int]:
    parsed = urlsplit(value)
    return (parsed.scheme.lower(), parsed.hostname or "", parsed.port or 443)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Securely fetch a Pretty Listener release publication bundle.",
    )
    parser.add_argument("--url", required=True, help="Protected HTTPS bundle URL")
    parser.add_argument("--sha256", required=True, help="Exact bundle SHA-256")
    parser.add_argument(
        "--output", required=True, type=Path, help="New output directory"
    )
    parser.add_argument(
        "--authorization-env",
        default=AUTHORIZATION_ENV,
        help="Environment variable containing the optional Authorization value",
    )
    parser.add_argument(
        "--max-download-bytes",
        type=int,
        default=DEFAULT_MAX_DOWNLOAD_BYTES,
    )
    parser.add_argument(
        "--max-extracted-bytes",
        type=int,
        default=DEFAULT_MAX_EXTRACTED_BYTES,
    )
    parser.add_argument("--max-members", type=int, default=DEFAULT_MAX_MEMBERS)
    parser.add_argument("--timeout-seconds", type=float, default=120.0)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if not ENVIRONMENT_NAME_PATTERN.fullmatch(args.authorization_env):
        print(
            "fetch-release-bundle: invalid Authorization environment name",
            file=sys.stderr,
        )
        return 2
    try:
        fetch_release_bundle(
            url=args.url,
            expected_sha256=args.sha256,
            output=args.output,
            authorization=os.environ.get(args.authorization_env),
            max_download_bytes=args.max_download_bytes,
            max_extracted_bytes=args.max_extracted_bytes,
            max_members=args.max_members,
            timeout_seconds=args.timeout_seconds,
        )
    except ReleaseBundleError as error:
        print(f"fetch-release-bundle: {error}", file=sys.stderr)
        return 2
    print(f"Release bundle verified and extracted to {args.output.absolute()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
