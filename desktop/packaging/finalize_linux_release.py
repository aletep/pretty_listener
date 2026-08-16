from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from release_tools import (
    load_linuxdeploy_manifest,
    project_version,
    sha256,
    source_revision,
    validate_ffmpeg_release_target,
    validate_release_cloud_config,
)

SIGNATURE_NAME = "desktop-release-manifest.json.sig"
PUBLIC_KEY_NAME = "desktop-release-public-key.pem"
REVISION_PATTERN = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
FORBIDDEN_PAYLOAD_PARTS = (
    "av.libs",
    "libx264",
    "libx265",
)


def _artifact_names(version: str) -> tuple[str, str]:
    return (
        f"pretty-listener_{version}_amd64.deb",
        f"PrettyListener-{version}-x86_64.AppImage",
    )


def _self_test_names() -> tuple[str, str]:
    return ("self-test-linux-deb.json", "self-test-linux-appimage.json")


def _commit_timestamp(revision: str) -> str:
    completed = subprocess.run(
        ["git", "show", "-s", "--format=%ct", revision],
        capture_output=True,
        text=True,
        check=True,
        cwd=Path(__file__).resolve().parents[1],
    )
    epoch = int(completed.stdout.strip())
    return (
        datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z")
    )


def _load_self_tests(
    release_dir: Path,
    version: str,
    expected_revision: str,
) -> tuple[list[dict[str, Any]], dict[str, object]]:
    reports: list[dict[str, Any]] = []
    cloud_config: dict[str, object] | None = None
    for name in _self_test_names():
        path = release_dir / name
        if path.is_symlink() or not path.is_file():
            raise RuntimeError(f"Missing packaged self-test report: {name}")
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Invalid packaged self-test report: {name}") from exc
        capabilities = report.get("capabilities")
        if (
            report.get("success") is not True
            or report.get("frozen") is not True
            or report.get("version") != version
            or not isinstance(capabilities, dict)
        ):
            raise RuntimeError(f"Packaged self-test did not pass: {name}")
        expected_capabilities = {
            "source_revision": expected_revision,
            "platform": "linux",
            "architecture": "x86_64",
            "audio_backend": "PulseAudio",
            "builtin_summary_accelerator": "cpu",
            "bundled_ffmpeg": True,
            "bundled_ffprobe": True,
            "bundled_parakeet_runtime": False,
        }
        mismatched = [
            key
            for key, expected in expected_capabilities.items()
            if capabilities.get(key) != expected
        ]
        if mismatched:
            raise RuntimeError(
                f"Self-test capabilities mismatch in {name}: {', '.join(mismatched)}"
            )
        raw_cloud_config = report.get("cloud_config")
        if not isinstance(raw_cloud_config, dict):
            raise TypeError(f"Self-test cloud config is missing: {name}")
        validated_cloud_config = validate_release_cloud_config(raw_cloud_config)
        if cloud_config is None:
            cloud_config = validated_cloud_config
        elif validated_cloud_config != cloud_config:
            raise RuntimeError("Linux artifacts contain different cloud configurations")
        reports.append(
            {
                "name": name,
                "sha256": sha256(path),
                "capabilities": capabilities,
            }
        )
    if cloud_config is None:
        raise RuntimeError("Linux release has no validated cloud configuration")
    return reports, cloud_config


def _load_linux_ffmpeg_provenance(path: Path) -> dict[str, object]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"FFmpeg manifest is missing or invalid: {path}") from exc
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        raise RuntimeError("FFmpeg manifest schema_version must be 1")
    targets = raw.get("targets")
    target = targets.get("linux-x64") if isinstance(targets, dict) else None
    if not isinstance(target, dict):
        raise TypeError("FFmpeg manifest has no linux-x64 target")
    validate_ffmpeg_release_target("linux-x64", target)
    return {"schema_version": 1, "targets": {"linux-x64": target}}


def _forbidden_payload_paths(root: Path) -> list[str]:
    findings: list[str] = []
    for path in root.rglob("*"):
        relative = path.relative_to(root).as_posix()
        lowered = relative.casefold()
        segments = tuple(part.casefold() for part in path.relative_to(root).parts)
        if (
            any(part in lowered for part in FORBIDDEN_PAYLOAD_PARTS)
            or any(segment == "av" for segment in segments)
            or any(
                segment.startswith("av-") and segment.endswith(".dist-info")
                for segment in segments
            )
        ):
            findings.append(relative)
    return sorted(findings)


def _verify_artifact_payload(path: Path) -> dict[str, object]:
    # Extraction runs from a temporary directory, so a release path supplied
    # relative to the repository would otherwise be resolved from the wrong cwd.
    path = path.resolve()
    with tempfile.TemporaryDirectory(prefix="pretty-listener-payload-") as temporary:
        root = Path(temporary) / "root"
        root.mkdir()
        if path.suffix == ".deb":
            command = ["dpkg-deb", "-x", str(path), str(root)]
        elif path.name.endswith(".AppImage"):
            command = [str(path), "--appimage-extract"]
        else:
            raise RuntimeError(f"Unsupported Linux artifact: {path.name}")
        completed = subprocess.run(
            command,
            cwd=root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"},
        )
        if completed.returncode != 0:
            raise RuntimeError(
                f"Could not inspect {path.name}: {completed.stderr.strip() or completed.returncode}"
            )
        findings = _forbidden_payload_paths(root)
        if findings:
            raise RuntimeError(
                f"Forbidden PyAV/GPL codec payload in {path.name}: {', '.join(findings[:8])}"
            )
    return {
        "artifact": path.name,
        "pyav_absent": True,
        "gpl_codec_libraries_absent": True,
    }


def _load_private_key(path: Path) -> Ed25519PrivateKey:
    key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise TypeError("Linux release private key must be Ed25519")
    return key


def _load_public_key(path: Path) -> tuple[Ed25519PublicKey, bytes]:
    pem = path.read_bytes()
    key = serialization.load_pem_public_key(pem)
    if not isinstance(key, Ed25519PublicKey):
        raise TypeError("Linux release public key must be Ed25519")
    canonical = key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    if pem != canonical:
        raise RuntimeError("Linux release public key PEM is not canonical")
    return key, canonical


def finalize_linux_release(
    release_dir: Path,
    version: str,
    private_key_path: Path,
    public_key_path: Path,
    ffmpeg_manifest_path: Path,
    linuxdeploy_manifest_path: Path,
) -> dict[str, object]:
    if not release_dir.is_dir():
        raise RuntimeError(f"Release directory is missing: {release_dir}")
    expected_revision = source_revision()
    if not REVISION_PATTERN.fullmatch(expected_revision):
        raise RuntimeError("Release source revision is invalid")

    artifact_names = _artifact_names(version)
    allowed = {
        *artifact_names,
        *_self_test_names(),
        "SHA256SUMS",
        "release-manifest.json",
        SIGNATURE_NAME,
        PUBLIC_KEY_NAME,
    }
    unexpected = sorted(
        path.name for path in release_dir.iterdir() if path.name not in allowed
    )
    if unexpected:
        raise RuntimeError(
            "Unexpected files in Linux release: " + ", ".join(unexpected)
        )

    artifacts: list[dict[str, object]] = []
    payload_checks: list[dict[str, object]] = []
    for name in artifact_names:
        path = release_dir / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size <= 0:
            raise RuntimeError(f"Missing Linux release artifact: {name}")
        artifacts.append(
            {"name": name, "size_bytes": path.stat().st_size, "sha256": sha256(path)}
        )
        payload_checks.append(_verify_artifact_payload(path))

    self_tests, cloud_config = _load_self_tests(
        release_dir,
        version,
        expected_revision,
    )
    ffmpeg = _load_linux_ffmpeg_provenance(ffmpeg_manifest_path)
    linuxdeploy = load_linuxdeploy_manifest(linuxdeploy_manifest_path)
    private_key = _load_private_key(private_key_path)
    public_key, public_pem = _load_public_key(public_key_path)
    derived_public = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    if derived_public != public_pem:
        raise RuntimeError(
            "Linux release private key does not match the pinned public key"
        )
    public_key_sha256 = hashlib.sha256(public_pem).hexdigest()

    checksums = "".join(
        f"{artifact['sha256']}  {artifact['name']}\n" for artifact in artifacts
    )
    (release_dir / "SHA256SUMS").write_text(checksums, encoding="utf-8")
    (release_dir / PUBLIC_KEY_NAME).write_bytes(public_pem)

    manifest: dict[str, object] = {
        "schema_version": 1,
        "application": "Pretty Listener",
        "version": version,
        "source_revision": expected_revision,
        "created_at": _commit_timestamp(expected_revision),
        "signed": True,
        "platforms": ["linux-x86_64"],
        "signing": {
            "method": "ed25519",
            "public_key_file": PUBLIC_KEY_NAME,
            "public_key_sha256": public_key_sha256,
            "signature_file": SIGNATURE_NAME,
            "signature_encoding": "base64",
        },
        "cloud_config": cloud_config,
        "artifacts": artifacts,
        "self_tests": self_tests,
        "payload_checks": payload_checks,
        "ffmpeg": ffmpeg,
        "linuxdeploy": linuxdeploy,
    }
    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    signature = private_key.sign(manifest_bytes)
    public_key.verify(signature, manifest_bytes)
    (release_dir / "release-manifest.json").write_bytes(manifest_bytes)
    (release_dir / SIGNATURE_NAME).write_text(
        base64.b64encode(signature).decode("ascii") + "\n",
        encoding="ascii",
    )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--release-dir", type=Path)
    parser.add_argument("--version")
    parser.add_argument("--private-key", type=Path, required=True)
    parser.add_argument(
        "--public-key",
        type=Path,
        default=Path(__file__).resolve().parents[2]
        / "release"
        / "keys"
        / "linux-ed25519-public.pem",
    )
    parser.add_argument(
        "--ffmpeg-manifest",
        type=Path,
        default=Path(__file__).with_name("ffmpeg-manifest.json"),
    )
    parser.add_argument(
        "--linuxdeploy-manifest",
        type=Path,
        default=Path(__file__).with_name("linuxdeploy-manifest.json"),
    )
    args = parser.parse_args()
    version = args.version or project_version()
    release_dir = args.release_dir or Path("dist") / "release" / version
    finalize_linux_release(
        release_dir=release_dir,
        version=version,
        private_key_path=args.private_key,
        public_key_path=args.public_key,
        ffmpeg_manifest_path=args.ffmpeg_manifest,
        linuxdeploy_manifest_path=args.linuxdeploy_manifest,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
