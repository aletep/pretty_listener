#!/usr/bin/env python3
"""Fail-closed validation for a public Pretty Listener Android release."""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import re
import ssl
import stat
import subprocess
import sys
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import SplitResult, urlsplit

APPLICATION_ID = "com.prettylistener.pretty_listener"
MOBILE_CLIENT_ID = "pretty-listener-mobile"
PROVENANCE_KEYS = {
    "api_base_url": "com.prettylistener.release.API_BASE_URL",
    "oidc_issuer": "com.prettylistener.release.OIDC_ISSUER",
    "mobile_client_id": "com.prettylistener.release.OIDC_MOBILE_CLIENT_ID",
    "source_revision": "com.prettylistener.release.BUILD_SOURCE_REVISION",
}
_REVISION_PATTERN = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", re.IGNORECASE)
_FINGERPRINT_PATTERN = re.compile(r"[0-9a-f]{64}", re.IGNORECASE)
_FORBIDDEN_HOST_SUFFIXES = (
    ".example",
    ".invalid",
    ".local",
    ".localhost",
    ".test",
)
_FORBIDDEN_ENDPOINT_MARKERS = (
    "debug",
    "demo",
    "example.com",
    "example.org",
    "example.net",
    "release-preflight",
    "release-smoke",
)


class AndroidReleasePolicyError(RuntimeError):
    """Raised when an Android release input or artifact is unsafe."""

    def __init__(self, issues: Sequence[str] | str) -> None:
        self.issues = (issues,) if isinstance(issues, str) else tuple(issues)
        super().__init__(
            "Android release validation failed:\n- " + "\n- ".join(self.issues)
        )


@dataclass(frozen=True)
class AndroidReleaseInputs:
    api_base_url: str
    oidc_issuer: str
    source_revision: str
    expected_certificate_sha256: str


@dataclass(frozen=True)
class AndroidApkMetadata:
    application_id: str
    version_name: str
    version_code: int
    min_sdk: int
    native_abis: frozenset[str]
    api_base_url: str
    oidc_issuer: str
    mobile_client_id: str
    source_revision: str


CommandRunner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]


def normalize_fingerprint(value: str) -> str:
    normalized = value.strip().replace(":", "").lower()
    if not _FINGERPRINT_PATTERN.fullmatch(normalized):
        raise AndroidReleasePolicyError(
            "Android release certificate fingerprint must be a full SHA-256 digest"
        )
    return normalized


def validate_release_inputs(
    *,
    api_base_url: str,
    oidc_issuer: str,
    source_revision: str,
    expected_certificate_sha256: str,
) -> AndroidReleaseInputs:
    revision = source_revision.strip().lower()
    if not _REVISION_PATTERN.fullmatch(revision):
        raise AndroidReleasePolicyError(
            "BUILD_SOURCE_REVISION must be a full 40- or 64-character Git revision"
        )
    api = _validate_endpoint(
        api_base_url,
        label="API_BASE_URL",
        required_path_suffix="/api",
    )
    issuer = _validate_endpoint(
        oidc_issuer,
        label="OIDC_ISSUER",
        required_path_suffix="/realms/pretty-listener",
    )
    return AndroidReleaseInputs(
        api_base_url=api,
        oidc_issuer=issuer,
        source_revision=revision,
        expected_certificate_sha256=normalize_fingerprint(expected_certificate_sha256),
    )


def _validate_endpoint(value: str, *, label: str, required_path_suffix: str) -> str:
    candidate = value.strip()
    issues: list[str] = []
    try:
        parsed = urlsplit(candidate)
        port = parsed.port
    except ValueError:
        parsed = SplitResult("", "", "", "", "")
        port = None
        issues.append(f"{label} is not a valid URL")
    host = (parsed.hostname or "").rstrip(".").lower()
    path = parsed.path.rstrip("/")
    if candidate != value or candidate.endswith("/"):
        issues.append(
            f"{label} must use its canonical form without whitespace/trailing slash"
        )
    if parsed.scheme != "https" or not host:
        issues.append(f"{label} must be an absolute HTTPS URL")
    if parsed.username is not None or parsed.password is not None:
        issues.append(f"{label} must not contain credentials")
    if "?" in candidate or "#" in candidate:
        issues.append(f"{label} must not contain a query or fragment")
    if any(character.isspace() for character in candidate):
        issues.append(f"{label} must not contain whitespace")
    if port not in (None, 443):
        issues.append(f"{label} must use the standard HTTPS port")
    if not path.endswith(required_path_suffix):
        issues.append(f"{label} path must end with {required_path_suffix}")
    if "%" in parsed.path or "//" in parsed.path:
        issues.append(f"{label} path must not contain encoded or empty segments")
    if any(segment in {".", ".."} for segment in parsed.path.split("/")):
        issues.append(f"{label} path must not contain dot segments")
    if parsed.hostname is not None and parsed.hostname.endswith("."):
        issues.append(f"{label} must use a canonical DNS hostname")
    if (
        host == "localhost"
        or host.endswith(_FORBIDDEN_HOST_SUFFIXES)
        or any(marker in host for marker in _FORBIDDEN_ENDPOINT_MARKERS)
    ):
        issues.append(f"{label} uses a development or reserved hostname")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None or (host and "." not in host):
        issues.append(f"{label} must use a public DNS hostname, not an address literal")
    if issues:
        raise AndroidReleasePolicyError(issues)
    return candidate


def validate_clean_head(repository_root: Path, source_revision: str) -> None:
    root = repository_root.resolve()
    try:
        top_level = _git(root, "rev-parse", "--show-toplevel")
        head = _git(root, "rev-parse", "HEAD").lower()
        status_output = _git(
            root,
            "status",
            "--porcelain=v1",
            "--untracked-files=all",
        )
    except (OSError, subprocess.CalledProcessError) as error:
        raise AndroidReleasePolicyError("could not inspect the Git checkout") from error
    if Path(top_level).resolve() != root:
        raise AndroidReleasePolicyError(
            "repository root is not the Git top-level directory"
        )
    if head != source_revision.lower():
        raise AndroidReleasePolicyError("BUILD_SOURCE_REVISION does not equal Git HEAD")
    if status_output:
        raise AndroidReleasePolicyError(
            "Android production builds require a clean Git checkout"
        )


def _git(root: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *arguments],
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    ).stdout.strip()


def certificate_sha256(pem_bytes: bytes) -> str:
    try:
        pem_text = pem_bytes.decode("ascii")
        der_bytes = ssl.PEM_cert_to_DER_cert(pem_text)
    except (UnicodeDecodeError, ValueError) as error:
        raise AndroidReleasePolicyError(
            "Android release certificate is not valid PEM"
        ) from error
    return hashlib.sha256(der_bytes).hexdigest()


def validate_keystore_identity(
    *,
    repository_root: Path,
    keystore_path: Path,
    key_alias: str,
    expected_certificate_sha256: str,
    pinned_certificate_path: Path,
    keytool_path: Path,
    command_runner: CommandRunner | None = None,
) -> None:
    root = repository_root.resolve()
    if not keystore_path.is_absolute():
        raise AndroidReleasePolicyError(
            "PRETTY_LISTENER_ANDROID_KEYSTORE must be absolute"
        )
    if keystore_path.is_symlink() or not keystore_path.is_file():
        raise AndroidReleasePolicyError(
            "Android release keystore must be a regular file"
        )
    keystore = keystore_path.resolve()
    if keystore == root or root in keystore.parents:
        raise AndroidReleasePolicyError(
            "Android release keystore must stay outside Git"
        )
    if stat.S_IMODE(keystore.stat().st_mode) & 0o077:
        raise AndroidReleasePolicyError(
            "Android release keystore must not be readable by group or other users"
        )
    if not key_alias.strip() or "\n" in key_alias or "\r" in key_alias:
        raise AndroidReleasePolicyError("Android release key alias is invalid")
    if not pinned_certificate_path.is_file():
        raise AndroidReleasePolicyError("pinned Android release certificate is missing")
    expected = normalize_fingerprint(expected_certificate_sha256)
    pinned = certificate_sha256(pinned_certificate_path.read_bytes())
    if pinned != expected:
        raise AndroidReleasePolicyError(
            "fingerprint input does not match the pinned Android release certificate"
        )
    if not os.environ.get("PRETTY_LISTENER_ANDROID_STORE_PASSWORD"):
        raise AndroidReleasePolicyError(
            "PRETTY_LISTENER_ANDROID_STORE_PASSWORD is required"
        )
    runner = command_runner or _run_text_command
    try:
        result = runner(
            [
                str(keytool_path),
                "-exportcert",
                "-rfc",
                "-keystore",
                str(keystore),
                "-storepass:env",
                "PRETTY_LISTENER_ANDROID_STORE_PASSWORD",
                "-alias",
                key_alias,
            ]
        )
    except (OSError, subprocess.CalledProcessError) as error:
        raise AndroidReleasePolicyError(
            "keytool could not export the configured Android signing certificate"
        ) from error
    actual = certificate_sha256(result.stdout.encode("ascii"))
    if actual != expected:
        raise AndroidReleasePolicyError(
            "Android keystore alias does not match the expected release certificate"
        )


def _run_text_command(arguments: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(arguments),
        check=True,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=60,
    )


def parse_manifest_metadata(xml_tree: str) -> dict[str, str]:
    result: dict[str, str] = {}
    lines = xml_tree.splitlines()
    index = 0
    while index < len(lines):
        element = re.match(r"^(\s*)E: meta-data\b", lines[index])
        if not element:
            index += 1
            continue
        indentation = len(element.group(1))
        name: str | None = None
        value: str | None = None
        index += 1
        while index < len(lines):
            line = lines[index]
            next_element = re.match(r"^(\s*)E: ", line)
            if next_element and len(next_element.group(1)) <= indentation:
                break
            if name is None:
                match = re.search(r'A: android:name(?:\([^)]*\))?="([^"]*)"', line)
                if match:
                    name = match.group(1)
            if value is None:
                match = re.search(r'A: android:value(?:\([^)]*\))?="([^"]*)"', line)
                if match:
                    value = match.group(1)
            index += 1
        if name is not None and value is not None:
            if name in result:
                raise AndroidReleasePolicyError(
                    f"duplicate Android manifest metadata: {name}"
                )
            result[name] = value
    return result


def parse_apk_metadata(badging: str, xml_tree: str) -> AndroidApkMetadata:
    package_line = next(
        (line for line in badging.splitlines() if line.startswith("package:")), ""
    )
    application_id = _badging_value(package_line, "name")
    version_name = _badging_value(package_line, "versionName")
    version_code_text = _badging_value(package_line, "versionCode")
    sdk_line = next(
        (line for line in badging.splitlines() if line.startswith("sdkVersion:")), ""
    )
    sdk_match = re.fullmatch(r"sdkVersion:'(\d+)'", sdk_line)
    native_line = next(
        (line for line in badging.splitlines() if line.startswith("native-code:")), ""
    )
    native_abis = frozenset(re.findall(r"'([^']+)'", native_line))
    manifest = parse_manifest_metadata(xml_tree)
    missing = [value for value in PROVENANCE_KEYS.values() if value not in manifest]
    if missing:
        raise AndroidReleasePolicyError(
            "Android release provenance is missing: " + ", ".join(missing)
        )
    try:
        version_code = int(version_code_text)
    except ValueError as error:
        raise AndroidReleasePolicyError("APK versionCode is invalid") from error
    if (
        application_id != APPLICATION_ID
        or not version_name
        or version_code <= 0
        or sdk_match is None
    ):
        raise AndroidReleasePolicyError("APK package identity is invalid")
    if "application-debuggable" in badging:
        raise AndroidReleasePolicyError("debuggable APKs cannot be published")
    return AndroidApkMetadata(
        application_id=application_id,
        version_name=version_name,
        version_code=version_code,
        min_sdk=int(sdk_match.group(1)),
        native_abis=native_abis,
        api_base_url=manifest[PROVENANCE_KEYS["api_base_url"]],
        oidc_issuer=manifest[PROVENANCE_KEYS["oidc_issuer"]],
        mobile_client_id=manifest[PROVENANCE_KEYS["mobile_client_id"]],
        source_revision=manifest[PROVENANCE_KEYS["source_revision"]],
    )


def _badging_value(package_line: str, name: str) -> str:
    match = re.search(rf"\b{re.escape(name)}='([^']*)'", package_line)
    return match.group(1) if match else ""


def validate_apksigner_output(output: str, expected_certificate_sha256: str) -> None:
    expected = normalize_fingerprint(expected_certificate_sha256)
    signers = [
        normalize_fingerprint(value)
        for value in re.findall(
            r"Signer #\d+ certificate SHA-256 digest:\s*([0-9a-f:]+)",
            output,
            flags=re.IGNORECASE,
        )
    ]
    if signers != [expected]:
        raise AndroidReleasePolicyError("APK has an unexpected or ambiguous signer")
    if re.search(r"Signer #\d+ certificate DN:.*\bDebug\b", output, re.IGNORECASE):
        raise AndroidReleasePolicyError("debug-signed APKs cannot be published")
    if not re.search(
        r"Verified using v2 scheme \(APK Signature Scheme v2\): true",
        output,
        re.IGNORECASE,
    ):
        raise AndroidReleasePolicyError(
            "APK Signature Scheme v2 verification is required"
        )


def validate_output_metadata(path: Path, apk: AndroidApkMetadata) -> None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise AndroidReleasePolicyError(
            "Android output-metadata.json is invalid"
        ) from error
    if not isinstance(payload, dict):
        raise AndroidReleasePolicyError("Android output-metadata.json is invalid")
    elements = payload.get("elements")
    element = elements[0] if isinstance(elements, list) and len(elements) == 1 else None
    artifact_type = payload.get("artifactType")
    if (
        not isinstance(artifact_type, dict)
        or artifact_type.get("type") != "APK"
        or payload.get("applicationId") != apk.application_id
        or payload.get("variantName") != "release"
        or not isinstance(element, dict)
        or element.get("versionName") != apk.version_name
        or element.get("versionCode") != apk.version_code
        or element.get("outputFile") != "app-release.apk"
        or element.get("filters") not in ([], None)
    ):
        raise AndroidReleasePolicyError(
            "Flutter Android release metadata does not match the universal APK"
        )


def validate_android_artifact(
    *,
    apk_path: Path,
    metadata_path: Path,
    inputs: AndroidReleaseInputs,
    apksigner_path: Path,
    aapt_path: Path,
    command_runner: CommandRunner | None = None,
) -> AndroidApkMetadata:
    if apk_path.is_symlink() or not apk_path.is_file():
        raise AndroidReleasePolicyError("release APK must be a regular file")
    try:
        with zipfile.ZipFile(apk_path) as archive:
            names = archive.namelist()
            corrupt = archive.testzip()
    except (OSError, zipfile.BadZipFile) as error:
        raise AndroidReleasePolicyError(
            "release APK is not a valid ZIP archive"
        ) from error
    if corrupt is not None or len(names) != len(set(names)):
        raise AndroidReleasePolicyError(
            "release APK is corrupt or has duplicate entries"
        )
    runner = command_runner or _run_text_command
    try:
        signer = runner(
            [
                str(apksigner_path),
                "verify",
                "--verbose",
                "--print-certs",
                str(apk_path),
            ]
        )
        badging = runner([str(aapt_path), "dump", "badging", str(apk_path)])
        xml_tree = runner(
            [str(aapt_path), "dump", "xmltree", str(apk_path), "AndroidManifest.xml"]
        )
    except (OSError, subprocess.CalledProcessError) as error:
        raise AndroidReleasePolicyError(
            "Android build-tools could not verify the release APK"
        ) from error
    validate_apksigner_output(signer.stdout, inputs.expected_certificate_sha256)
    apk = parse_apk_metadata(badging.stdout, xml_tree.stdout)
    if (
        apk.api_base_url != inputs.api_base_url
        or apk.oidc_issuer != inputs.oidc_issuer
        or apk.mobile_client_id != MOBILE_CLIENT_ID
        or apk.source_revision.lower() != inputs.source_revision
    ):
        raise AndroidReleasePolicyError(
            "APK identity or embedded production configuration does not match inputs"
        )
    if apk.min_sdk != 24:
        raise AndroidReleasePolicyError("public Android APK must retain minSdk 24")
    required_abis = {"arm64-v8a", "armeabi-v7a", "x86_64"}
    if not required_abis.issubset(apk.native_abis):
        raise AndroidReleasePolicyError(
            "public Android APK is not universal for all supported Flutter ABIs"
        )
    validate_output_metadata(metadata_path, apk)
    return apk


def _common_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--api-base-url", required=True)
    parser.add_argument("--oidc-issuer", required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--expected-cert-sha256", required=True)


def _parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    preflight = commands.add_parser("preflight")
    _common_arguments(preflight)
    preflight.add_argument("--repository-root", type=Path, required=True)
    preflight.add_argument("--keystore", type=Path, required=True)
    preflight.add_argument("--key-alias", required=True)
    preflight.add_argument("--pinned-certificate", type=Path, required=True)
    preflight.add_argument("--keytool", type=Path, required=True)
    artifact = commands.add_parser("artifact")
    _common_arguments(artifact)
    artifact.add_argument("--apk", type=Path, required=True)
    artifact.add_argument("--metadata", type=Path, required=True)
    artifact.add_argument("--apksigner", type=Path, required=True)
    artifact.add_argument("--aapt", type=Path, required=True)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    try:
        inputs = validate_release_inputs(
            api_base_url=args.api_base_url,
            oidc_issuer=args.oidc_issuer,
            source_revision=args.source_revision,
            expected_certificate_sha256=args.expected_cert_sha256,
        )
        if args.command == "preflight":
            validate_clean_head(args.repository_root, inputs.source_revision)
            validate_keystore_identity(
                repository_root=args.repository_root,
                keystore_path=args.keystore,
                key_alias=args.key_alias,
                expected_certificate_sha256=inputs.expected_certificate_sha256,
                pinned_certificate_path=args.pinned_certificate,
                keytool_path=args.keytool,
            )
            print("Android release inputs, clean HEAD, and signing identity verified.")
        else:
            result = validate_android_artifact(
                apk_path=args.apk,
                metadata_path=args.metadata,
                inputs=inputs,
                apksigner_path=args.apksigner,
                aapt_path=args.aapt,
            )
            print(
                "Android release APK verified: "
                f"{result.application_id} {result.version_name} ({result.version_code})."
            )
    except AndroidReleasePolicyError as error:
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
