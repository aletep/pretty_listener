from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

from release_tools import project_version, sha256

PACKAGING_DIR = Path(__file__).resolve().parent
FFMPEG_TARGETS = (
    "windows-x64",
    "linux-x64",
    "macos-arm64",
    "macos-x86_64",
)


def required_artifact_names(version: str) -> tuple[str, ...]:
    return (
        f"PrettyListener-{version}-windows-x64-setup.exe",
        f"PrettyListener-{version}-windows-x64.exe",
        f"pretty-listener_{version}_amd64.deb",
        f"PrettyListener-{version}-x86_64.AppImage",
        f"PrettyListener-{version}-macos-arm64.dmg",
        f"PrettyListener-{version}-macos-x86_64.dmg",
    )


def required_self_test_names() -> tuple[str, ...]:
    return tuple(self_test_expectations())


def self_test_expectations() -> dict[str, dict[str, object]]:
    return {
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


def load_ffmpeg_provenance(manifest_path: Path) -> dict[str, object]:
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    targets = raw.get("targets")
    if not isinstance(targets, dict):
        raise RuntimeError("FFmpeg manifest has no targets")
    required_fields = (
        "version",
        "binary_archive_url",
        "binary_archive_sha256",
        "source_archive_url",
        "source_archive_sha256",
        "license",
        "build_configuration",
        "files",
    )
    selected: dict[str, object] = {}
    for target in FFMPEG_TARGETS:
        value = targets.get(target)
        if not isinstance(value, dict):
            raise RuntimeError(f"FFmpeg manifest has no target {target}")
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


def finalize(
    release_dir: Path,
    version: str,
    ffmpeg_manifest_path: Path | None = None,
) -> dict[str, object]:
    missing = [
        name
        for name in required_artifact_names(version)
        if not (release_dir / name).is_file()
        or (release_dir / name).stat().st_size <= 0
    ]
    if missing:
        raise RuntimeError("Missing release artifacts: " + ", ".join(missing))
    self_tests = []
    for name in required_self_test_names():
        report_path = release_dir / name
        if not report_path.is_file():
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
        expected = self_test_expectations()[name]
        mismatched = [
            key for key, value in expected.items() if capabilities.get(key) != value
        ]
        if capabilities.get("bundled_ffmpeg") is not True:
            mismatched.append("bundled_ffmpeg")
        if capabilities.get("bundled_ffprobe") is not True:
            mismatched.append("bundled_ffprobe")
        if mismatched:
            raise RuntimeError(
                f"Self-test capabilities mismatch in {name}: {', '.join(mismatched)}"
            )
        self_tests.append(
            {
                "name": name,
                "sha256": sha256(report_path),
                "version": report.get("version"),
                "frozen": report.get("frozen"),
                "capabilities": capabilities,
            }
        )
    ffmpeg = load_ffmpeg_provenance(
        ffmpeg_manifest_path or PACKAGING_DIR / "ffmpeg-manifest.json"
    )
    artifacts = []
    checksum_lines = []
    for name in required_artifact_names(version):
        path = release_dir / name
        digest = sha256(path)
        checksum_lines.append(f"{digest}  {name}")
        artifacts.append(
            {
                "name": name,
                "size_bytes": path.stat().st_size,
                "sha256": digest,
            }
        )
    (release_dir / "SHA256SUMS").write_text(
        "\n".join(checksum_lines) + "\n", encoding="utf-8"
    )
    manifest = {
        "schema_version": 1,
        "application": "Pretty Listener",
        "version": version,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "signed": False,
        "artifacts": artifacts,
        "self_tests": self_tests,
        "ffmpeg": ffmpeg,
    }
    (release_dir / "release-manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--release-dir", type=Path)
    parser.add_argument("--version")
    parser.add_argument("--ffmpeg-manifest", type=Path)
    args = parser.parse_args()
    version = args.version or project_version()
    release_dir = args.release_dir or Path("dist") / "release" / version
    finalize(release_dir, version, args.ffmpeg_manifest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
