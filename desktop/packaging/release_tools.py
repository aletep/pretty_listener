from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import platform
import subprocess
import re
import struct


ROOT = Path(__file__).resolve().parents[1]


def project_version(root: Path = ROOT) -> str:
    content = (root / "pyproject.toml").read_text(encoding="utf-8")
    project_match = re.search(r"(?ms)^\[project\]\s*(.*?)(?=^\[|\Z)", content)
    if project_match is None:
        raise RuntimeError("pyproject.toml has no [project] section")
    version_match = re.search(
        r'^version\s*=\s*["\']([^"\']+)["\']\s*$',
        project_match.group(1),
        re.MULTILINE,
    )
    if version_match is None:
        raise RuntimeError("pyproject.toml has no project.version")
    return version_match.group(1)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def check_clean(root: Path = ROOT) -> None:
    try:
        completed = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=normal"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        )
        dirty = completed.stdout.strip()
    except (FileNotFoundError, subprocess.CalledProcessError):
        from dulwich.porcelain import status
        from dulwich.repo import Repo

        result = status(Repo.discover(str(root)))
        staged_changes = any(result.staged.values())
        dirty = (
            ""
            if not (staged_changes or result.unstaged or result.untracked)
            else str(result)
        )
    if dirty:
        raise RuntimeError("Release builds require a clean working tree.\n" + dirty)


def verify_architecture(expected: str) -> None:
    current = platform.machine().lower()
    aliases = {
        "x86_64": {"x86_64", "amd64"},
        "arm64": {"arm64", "aarch64"},
    }
    if current not in aliases.get(expected, {expected}):
        raise RuntimeError(f"Expected architecture {expected}, current host is {current}")
    if expected in {"x86_64", "arm64"} and struct.calcsize("P") != 8:
        raise RuntimeError(
            f"Expected a 64-bit Python interpreter, got {struct.calcsize('P') * 8}-bit"
        )


def verify_ffmpeg_bundle(target: str, manifest_path: Path, binary_dir: Path) -> dict:
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    target_data = raw.get("targets", {}).get(target)
    if not isinstance(target_data, dict):
        raise RuntimeError(f"FFmpeg manifest has no target {target}")
    required_metadata = (
        "version",
        "binary_archive_url",
        "binary_archive_sha256",
        "source_archive_url",
        "source_archive_sha256",
        "license",
        "build_configuration",
    )
    missing = [
        name
        for name in required_metadata
        if not target_data.get(name)
        or "REPLACE_ME" in str(target_data.get(name)).upper()
    ]
    if missing:
        raise RuntimeError(f"FFmpeg metadata is incomplete for {target}: {', '.join(missing)}")
    files = target_data.get("files")
    if not isinstance(files, dict) or not files:
        raise RuntimeError(f"FFmpeg file hashes are missing for {target}")
    for filename, expected_hash in files.items():
        path = binary_dir / filename
        if not path.is_file():
            raise RuntimeError(f"Bundled FFmpeg file is missing: {path}")
        actual_hash = sha256(path)
        if actual_hash.lower() != str(expected_hash).lower():
            raise RuntimeError(
                f"FFmpeg checksum mismatch for {filename}: {actual_hash} != {expected_hash}"
            )
    return target_data


def write_capabilities(
    output: Path,
    platform_name: str,
    architecture: str,
    audio_backend: str,
    summary_accelerator: str,
    binary_dir: Path,
) -> None:
    suffix = ".exe" if platform_name == "windows" else ""
    data = {
        "platform": platform_name,
        "architecture": architecture,
        "audio_backend": audio_backend,
        "builtin_summary_accelerator": summary_accelerator,
        "bundled_ffmpeg": (binary_dir / f"ffmpeg{suffix}").is_file(),
        "bundled_ffprobe": (binary_dir / f"ffprobe{suffix}").is_file(),
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("version")
    subparsers.add_parser("check-clean")
    arch_parser = subparsers.add_parser("check-arch")
    arch_parser.add_argument("expected")
    verify_parser = subparsers.add_parser("verify-ffmpeg")
    verify_parser.add_argument("--target", required=True)
    verify_parser.add_argument("--manifest", type=Path, required=True)
    verify_parser.add_argument("--binary-dir", type=Path, required=True)
    capabilities_parser = subparsers.add_parser("write-capabilities")
    capabilities_parser.add_argument("--output", type=Path, required=True)
    capabilities_parser.add_argument("--platform", required=True)
    capabilities_parser.add_argument("--architecture", required=True)
    capabilities_parser.add_argument("--audio-backend", required=True)
    capabilities_parser.add_argument("--summary-accelerator", required=True)
    capabilities_parser.add_argument("--binary-dir", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "version":
        print(project_version())
    elif args.command == "check-clean":
        check_clean()
    elif args.command == "check-arch":
        verify_architecture(args.expected)
    elif args.command == "verify-ffmpeg":
        verify_ffmpeg_bundle(args.target, args.manifest, args.binary_dir)
    elif args.command == "write-capabilities":
        write_capabilities(
            args.output,
            args.platform,
            args.architecture,
            args.audio_backend,
            args.summary_accelerator,
            args.binary_dir,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
