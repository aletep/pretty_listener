from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path, PurePosixPath
import re

from release_tools import (
    LLAMA_CUDA_WHEEL_METADATA,
    PARAKEET_RUNTIME_METADATA,
    load_linuxdeploy_manifest,
    project_version,
    sha256,
    validate_ffmpeg_release_target,
    validate_llama_cuda_wheel_target,
    validate_parakeet_release_target,
    validate_release_cloud_config,
)

PACKAGING_DIR = Path(__file__).resolve().parent
FFMPEG_TARGETS = (
    "windows-x64",
    "linux-x64",
    "macos-arm64",
    "macos-x86_64",
)
PARAKEET_RUNTIME_TARGETS = (
    "windows-x64-cpu",
    "linux-x64-cpu",
    "macos-arm64-cpu",
    "macos-x64-cpu",
)


def signing_report_expectations(
    version: str,
    include_nvidia: bool = False,
) -> dict[str, dict[str, object]]:
    expectations: dict[str, dict[str, object]] = {
        "signing-windows.json": {
            "platform": "windows",
            "method": "authenticode-sha256-rfc3161",
            "artifacts": {
                f"PrettyListener-{version}-windows-x64-setup.exe",
                f"PrettyListener-{version}-windows-x64.exe",
            },
        },
        "signing-macos-arm64.json": {
            "platform": "macos",
            "method": "apple-developer-id-notarized",
            "artifacts": {f"PrettyListener-{version}-macos-arm64.dmg"},
        },
        "signing-macos-x86_64.json": {
            "platform": "macos",
            "method": "apple-developer-id-notarized",
            "artifacts": {f"PrettyListener-{version}-macos-x86_64.dmg"},
        },
    }
    if include_nvidia:
        expectations["signing-windows-nvidia.json"] = {
            "platform": "windows",
            "method": "authenticode-sha256-rfc3161",
            "artifacts": {
                f"PrettyListener-{version}-nvidia-windows-x64-setup.exe",
                f"PrettyListener-{version}-nvidia-windows-x64.exe",
            },
        }
    return expectations


def required_artifact_names(version: str) -> tuple[str, ...]:
    return (
        f"PrettyListener-{version}-windows-x64-setup.exe",
        f"PrettyListener-{version}-windows-x64.exe",
        f"pretty-listener_{version}_amd64.deb",
        f"PrettyListener-{version}-x86_64.AppImage",
        f"PrettyListener-{version}-macos-arm64.dmg",
        f"PrettyListener-{version}-macos-x86_64.dmg",
    )


def nvidia_artifact_names(version: str) -> tuple[str, ...]:
    return (
        f"PrettyListener-{version}-nvidia-windows-x64-setup.exe",
        f"PrettyListener-{version}-nvidia-windows-x64.exe",
        f"pretty-listener-nvidia_{version}_amd64.deb",
        f"PrettyListener-{version}-nvidia-x86_64.AppImage",
    )


def required_self_test_names() -> tuple[str, ...]:
    return tuple(self_test_expectations())


def self_test_expectations() -> dict[str, dict[str, object]]:
    expectations = {
        "self-test-windows-setup.json": {
            "platform": "windows",
            "architecture": "x86_64",
            "audio_backend": "WASAPI",
            "builtin_summary_accelerator": "cpu",
        },
        "self-test-windows-onefile.json": {
            "platform": "windows",
            "architecture": "x86_64",
            "audio_backend": "WASAPI",
            "builtin_summary_accelerator": "cpu",
        },
        "self-test-linux-deb.json": {
            "platform": "linux",
            "architecture": "x86_64",
            "audio_backend": "PulseAudio",
            "builtin_summary_accelerator": "cpu",
        },
        "self-test-linux-appimage.json": {
            "platform": "linux",
            "architecture": "x86_64",
            "audio_backend": "PulseAudio",
            "builtin_summary_accelerator": "cpu",
        },
        "self-test-macos-arm64.json": {
            "platform": "macos",
            "architecture": "arm64",
            "audio_backend": "CoreAudio + ScreenCaptureKit",
            "builtin_summary_accelerator": "metal",
        },
        "self-test-macos-x86_64.json": {
            "platform": "macos",
            "architecture": "x86_64",
            "audio_backend": "CoreAudio + ScreenCaptureKit",
            "builtin_summary_accelerator": "metal",
        },
    }
    for values in expectations.values():
        values["bundled_parakeet_runtime"] = True
    return expectations


def nvidia_self_test_expectations() -> dict[str, dict[str, object]]:
    expectations = {
        "self-test-windows-nvidia-setup.json": {
            "platform": "windows",
            "architecture": "x86_64",
            "audio_backend": "WASAPI",
            "builtin_summary_accelerator": "cuda",
        },
        "self-test-windows-nvidia-onefile.json": {
            "platform": "windows",
            "architecture": "x86_64",
            "audio_backend": "WASAPI",
            "builtin_summary_accelerator": "cuda",
        },
        "self-test-linux-nvidia-deb.json": {
            "platform": "linux",
            "architecture": "x86_64",
            "audio_backend": "PulseAudio",
            "builtin_summary_accelerator": "cuda",
        },
        "self-test-linux-nvidia-appimage.json": {
            "platform": "linux",
            "architecture": "x86_64",
            "audio_backend": "PulseAudio",
            "builtin_summary_accelerator": "cuda",
        },
    }
    for values in expectations.values():
        values["bundled_parakeet_runtime"] = True
    return expectations


def load_ffmpeg_provenance(manifest_path: Path) -> dict[str, object]:
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        raise RuntimeError("FFmpeg manifest schema_version must be 1")
    targets = raw.get("targets")
    if not isinstance(targets, dict):
        raise RuntimeError("FFmpeg manifest has no targets")
    required_fields = (
        "version",
        "binary_archive_url",
        "binary_archive_size",
        "binary_archive_sha256",
        "source_archive_url",
        "source_archive_size",
        "source_revision",
        "source_archive_sha256",
        "build_recipe_archive_url",
        "build_recipe_archive_size",
        "build_recipe_revision",
        "build_recipe_archive_sha256",
        "license",
        "build_configuration",
        "files",
    )
    selected: dict[str, object] = {}
    for target in FFMPEG_TARGETS:
        value = targets.get(target)
        if not isinstance(value, dict):
            raise RuntimeError(f"FFmpeg manifest has no target {target}")
        validate_ffmpeg_release_target(target, value)
        missing = [
            field
            for field in required_fields
            if not value.get(field) or "REPLACE_ME" in str(value.get(field)).upper()
        ]
        if missing:
            raise RuntimeError(
                f"FFmpeg provenance is incomplete for {target}: {', '.join(missing)}"
            )
        selected[target] = value
    return {
        "schema_version": raw.get("schema_version", 1),
        "targets": selected,
    }


def load_parakeet_runtime_provenance(manifest_path: Path) -> dict[str, object]:
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    targets = raw.get("targets")
    if not isinstance(targets, dict):
        raise RuntimeError("Parakeet runtime manifest has no targets")
    if any(
        raw.get(field) != value
        for field, value in PARAKEET_RUNTIME_METADATA.items()
    ):
        raise RuntimeError("Parakeet runtime provenance metadata is not pinned")
    required_target_fields = (
        "binary_archive_url",
        "binary_archive_sha256",
        "source_archive_url",
        "source_archive_sha256",
        "build_configuration",
        "license",
        "files",
    )
    selected: dict[str, object] = {}
    for target in PARAKEET_RUNTIME_TARGETS:
        value = targets.get(target)
        if not isinstance(value, dict) or value.get("release_ready") is not True:
            raise RuntimeError(f"Parakeet runtime provenance is blocked for {target}")
        validate_parakeet_release_target(target, value)
        missing = [
            field
            for field in required_target_fields
            if not value.get(field)
            or "REPLACE_ME" in str(value.get(field)).upper()
        ]
        if missing:
            raise RuntimeError(
                f"Parakeet runtime provenance is incomplete for {target}: "
                + ", ".join(missing)
            )
        if value.get("license") != "Apache-2.0":
            raise RuntimeError(f"Unexpected Parakeet runtime license for {target}")
        for hash_field in ("binary_archive_sha256", "source_archive_sha256"):
            if re.fullmatch(r"[0-9a-f]{64}", str(value.get(hash_field))) is None:
                raise RuntimeError(
                    f"Invalid Parakeet runtime {hash_field} for {target}"
                )
        files = value["files"]
        if not isinstance(files, dict) or not files:
            raise RuntimeError(f"Parakeet runtime files are missing for {target}")
        for filename, info in files.items():
            relative = PurePosixPath(str(filename))
            if relative.is_absolute() or ".." in relative.parts:
                raise RuntimeError(
                    f"Invalid Parakeet runtime path for {target}: {filename}"
                )
            if (
                not isinstance(info, dict)
                or not isinstance(info.get("size"), int)
                or info["size"] <= 0
                or re.fullmatch(r"[0-9a-f]{64}", str(info.get("sha256"))) is None
            ):
                raise RuntimeError(
                    f"Invalid Parakeet runtime file metadata for {target}: {filename}"
                )
        selected[target] = value
    return {
        "schema_version": raw.get("schema_version", 1),
        **{
            field: raw[field]
            for field in PARAKEET_RUNTIME_METADATA
            if field != "schema_version"
        },
        "targets": selected,
    }


def load_llama_cuda_provenance(manifest_path: Path) -> dict[str, object]:
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    if any(
        raw.get(field) != value
        for field, value in LLAMA_CUDA_WHEEL_METADATA.items()
    ):
        raise RuntimeError("llama.cpp CUDA wheel provenance metadata is not pinned")
    targets = raw.get("targets")
    if not isinstance(targets, dict):
        raise RuntimeError("llama.cpp CUDA wheel manifest has no targets")
    selected: dict[str, object] = {}
    for target in ("linux-x64", "windows-x64"):
        value = targets.get(target)
        if not isinstance(value, dict):
            raise RuntimeError(f"llama.cpp CUDA wheel provenance is missing for {target}")
        validate_llama_cuda_wheel_target(target, value)
        selected[target] = value
    return {
        **LLAMA_CUDA_WHEEL_METADATA,
        "targets": selected,
    }


def load_signing_reports(
    release_dir: Path,
    version: str,
    artifacts: dict[str, dict[str, object]],
    include_nvidia: bool,
) -> list[dict[str, object]]:
    expectations = signing_report_expectations(version, include_nvidia)
    actual_names = {path.name for path in release_dir.glob("signing-*.json")}
    unexpected = sorted(actual_names - set(expectations))
    if unexpected:
        raise RuntimeError("Unexpected signing reports: " + ", ".join(unexpected))
    selected: list[dict[str, object]] = []
    for report_name, expected in expectations.items():
        path = release_dir / report_name
        if path.is_symlink() or not path.is_file():
            raise RuntimeError(f"Missing native signing report: {report_name}")
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Invalid native signing report: {report_name}") from exc
        if not isinstance(report, dict) or report.get("schema_version") != 1:
            raise RuntimeError(f"Unsupported native signing report: {report_name}")
        for field in ("platform", "method"):
            if report.get(field) != expected[field]:
                raise RuntimeError(
                    f"Signing report {field} mismatch in {report_name}"
                )
        if report.get("status") != "verified":
            raise RuntimeError(f"Native signature was not verified: {report_name}")
        identity = str(report.get("identity") or "").strip()
        if report["platform"] == "windows":
            if re.fullmatch(r"[0-9a-fA-F]{40}", identity) is None:
                raise RuntimeError(f"Invalid Authenticode identity: {report_name}")
            if report.get("notarizations") not in (None, []):
                raise RuntimeError(
                    f"Windows signing report contains notarizations: {report_name}"
                )
        elif not identity.startswith("Developer ID Application:"):
            raise RuntimeError(f"Invalid Developer ID identity: {report_name}")

        entries = report.get("artifacts")
        if not isinstance(entries, list):
            raise RuntimeError(f"Signed artifacts are missing: {report_name}")
        by_name: dict[str, dict[str, object]] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                raise RuntimeError(f"Invalid signed artifact: {report_name}")
            name = str(entry.get("name") or "")
            if name in by_name:
                raise RuntimeError(
                    f"Duplicate signed artifact in {report_name}: {name}"
                )
            by_name[name] = entry
        expected_artifacts = expected["artifacts"]
        if set(by_name) != expected_artifacts:
            raise RuntimeError(f"Signed artifact set mismatch in {report_name}")
        for name, entry in by_name.items():
            actual = artifacts.get(name)
            if actual is None or any(
                entry.get(field) != actual[field]
                for field in ("sha256", "size_bytes")
            ):
                raise RuntimeError(
                    f"Signed artifact hash mismatch in {report_name}: {name}"
                )

        if report["platform"] == "macos":
            notarizations = report.get("notarizations")
            if not isinstance(notarizations, list) or len(notarizations) != 2:
                raise RuntimeError(
                    f"App and DMG notarizations are required: {report_name}"
                )
            for result in notarizations:
                if (
                    not isinstance(result, dict)
                    or result.get("status") != "Accepted"
                    or not str(result.get("id") or "").strip()
                    or re.fullmatch(
                        r"[0-9a-f]{64}", str(result.get("result_sha256") or "")
                    )
                    is None
                ):
                    raise RuntimeError(
                        f"Invalid accepted notarization in {report_name}"
                    )
        selected.append(
            {
                **report,
                "name": report_name,
                "report_sha256": sha256(path),
            }
        )
    return selected


def finalize(
    release_dir: Path,
    version: str,
    ffmpeg_manifest_path: Path | None = None,
    parakeet_runtime_manifest_path: Path | None = None,
    llama_cuda_manifest_path: Path | None = None,
    linuxdeploy_manifest_path: Path | None = None,
) -> dict[str, object]:
    nvidia_candidates = (
        *nvidia_artifact_names(version),
        *nvidia_self_test_expectations(),
    )
    include_nvidia = any((release_dir / name).exists() for name in nvidia_candidates)
    artifact_names = list(required_artifact_names(version))
    expectations = self_test_expectations()
    if include_nvidia:
        artifact_names.extend(nvidia_artifact_names(version))
        expectations.update(nvidia_self_test_expectations())
    if not release_dir.is_dir():
        raise RuntimeError(f"Release directory is missing: {release_dir}")
    allowed_entries = {
        *artifact_names,
        *expectations,
        *signing_report_expectations(version, include_nvidia),
        "SHA256SUMS",
        "release-manifest.json",
    }
    for manifest_path in (
        ffmpeg_manifest_path,
        parakeet_runtime_manifest_path,
        llama_cuda_manifest_path,
        linuxdeploy_manifest_path,
    ):
        if (
            manifest_path is not None
            and manifest_path.parent.resolve() == release_dir.resolve()
        ):
            allowed_entries.add(manifest_path.name)
    unexpected_entries = sorted(
        path.name for path in release_dir.iterdir() if path.name not in allowed_entries
    )
    if unexpected_entries:
        raise RuntimeError(
            "Unexpected files in release directory: " + ", ".join(unexpected_entries)
        )
    missing = [
        name
        for name in artifact_names
        if (release_dir / name).is_symlink()
        or not (release_dir / name).is_file()
        or (release_dir / name).stat().st_size <= 0
    ]
    if missing:
        raise RuntimeError("Missing release artifacts: " + ", ".join(missing))
    self_tests = []
    release_cloud_config: dict[str, object] | None = None
    release_source_revision: str | None = None
    for name in expectations:
        report_path = release_dir / name
        if report_path.is_symlink() or not report_path.is_file():
            raise RuntimeError(f"Missing packaged self-test report: {name}")
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if report.get("success") is not True:
            raise RuntimeError(f"Packaged self-test did not pass: {name}")
        if report.get("frozen") is not True:
            raise RuntimeError(f"Self-test did not run from a frozen package: {name}")
        if report.get("version") != version:
            raise RuntimeError(
                f"Self-test version mismatch in {name}: {report.get('version')} != {version}"
            )
        capabilities = report.get("capabilities")
        if not isinstance(capabilities, dict):
            raise RuntimeError(f"Self-test capabilities are missing: {name}")
        expected = expectations[name]
        mismatched = [
            key for key, value in expected.items() if capabilities.get(key) != value
        ]
        if capabilities.get("bundled_ffmpeg") is not True:
            mismatched.append("bundled_ffmpeg")
        if capabilities.get("bundled_ffprobe") is not True:
            mismatched.append("bundled_ffprobe")
        source_revision = str(capabilities.get("source_revision") or "").casefold()
        if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", source_revision) is None:
            mismatched.append("source_revision")
        if mismatched:
            raise RuntimeError(
                f"Self-test capabilities mismatch in {name}: {', '.join(mismatched)}"
            )
        if release_source_revision is None:
            release_source_revision = source_revision
        elif source_revision != release_source_revision:
            raise RuntimeError(
                f"Self-test source revision differs between release artifacts: {name}"
            )
        raw_cloud_config = report.get("cloud_config")
        if not isinstance(raw_cloud_config, dict):
            raise RuntimeError(f"Self-test cloud config is missing: {name}")
        try:
            cloud_config = validate_release_cloud_config(raw_cloud_config)
        except RuntimeError as exc:
            raise RuntimeError(f"Self-test cloud config is invalid in {name}: {exc}") from exc
        if release_cloud_config is None:
            release_cloud_config = cloud_config
        elif cloud_config != release_cloud_config:
            raise RuntimeError(
                f"Self-test cloud config differs between release artifacts: {name}"
            )
        self_tests.append(
            {
                "name": name,
                "sha256": sha256(report_path),
                "version": report.get("version"),
                "frozen": report.get("frozen"),
                "capabilities": capabilities,
                "cloud_config": cloud_config,
            }
        )
    ffmpeg = load_ffmpeg_provenance(
        ffmpeg_manifest_path or PACKAGING_DIR / "ffmpeg-manifest.json"
    )
    parakeet_runtime = load_parakeet_runtime_provenance(
        parakeet_runtime_manifest_path
        or PACKAGING_DIR / "parakeet-runtime-manifest.json"
    )
    linuxdeploy = load_linuxdeploy_manifest(
        linuxdeploy_manifest_path
        or PACKAGING_DIR / "linuxdeploy-manifest.json"
    )
    llama_cuda = None
    if include_nvidia:
        llama_cuda = load_llama_cuda_provenance(
            llama_cuda_manifest_path
            or PACKAGING_DIR / "llama-cuda-wheel-manifest.json"
        )
    artifacts = []
    artifact_index: dict[str, dict[str, object]] = {}
    checksum_lines = []
    for name in artifact_names:
        path = release_dir / name
        digest = sha256(path)
        checksum_lines.append(f"{digest}  {name}")
        entry = {
            "name": name,
            "size_bytes": path.stat().st_size,
            "sha256": digest,
        }
        artifacts.append(entry)
        artifact_index[name] = entry
    signing = load_signing_reports(
        release_dir,
        version,
        artifact_index,
        include_nvidia,
    )
    (release_dir / "SHA256SUMS").write_text(
        "\n".join(checksum_lines) + "\n", encoding="utf-8"
    )
    manifest = {
        "schema_version": 1,
        "application": "Pretty Listener",
        "version": version,
        "source_revision": release_source_revision,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "signed": True,
        "signing": signing,
        "cloud_config": release_cloud_config,
        "artifacts": artifacts,
        "self_tests": self_tests,
        "ffmpeg": ffmpeg,
        "parakeet_runtime": parakeet_runtime,
        "linuxdeploy": linuxdeploy,
    }
    if llama_cuda is not None:
        manifest["llama_cuda"] = llama_cuda
    (release_dir / "release-manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--release-dir", type=Path)
    parser.add_argument("--version")
    parser.add_argument("--ffmpeg-manifest", type=Path)
    parser.add_argument("--parakeet-runtime-manifest", type=Path)
    parser.add_argument("--llama-cuda-manifest", type=Path)
    parser.add_argument("--linuxdeploy-manifest", type=Path)
    args = parser.parse_args()
    version = args.version or project_version()
    release_dir = args.release_dir or Path("dist") / "release" / version
    finalize(
        release_dir,
        version,
        args.ffmpeg_manifest,
        args.parakeet_runtime_manifest,
        args.llama_cuda_manifest,
        args.linuxdeploy_manifest,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
