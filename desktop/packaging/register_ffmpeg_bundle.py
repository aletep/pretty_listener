from __future__ import annotations

import argparse
import json
from pathlib import Path

from release_tools import sha256, validate_ffmpeg_release_target


def register_bundle(
    manifest_path: Path,
    target: str,
    binary_dir: Path,
    version: str,
    binary_archive: Path,
    binary_archive_url: str,
    source_archive: Path,
    source_archive_url: str,
    source_revision: str,
    build_recipe_archive: Path,
    build_recipe_archive_url: str,
    build_recipe_revision: str,
    build_configuration: str,
    license_expression: str,
) -> None:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1:
        raise RuntimeError("FFmpeg manifest schema_version must be 1")
    files = {
        path.relative_to(binary_dir).as_posix(): sha256(path)
        for path in sorted(binary_dir.rglob("*"))
        if path.is_file()
    }
    required_names = {"ffmpeg.exe", "ffprobe.exe"} if target == "windows-x64" else {
        "ffmpeg",
        "ffprobe",
    }
    if not required_names.issubset(files):
        raise RuntimeError(
            f"{binary_dir} must contain: {', '.join(sorted(required_names))}"
        )
    target_data = {
        "version": version,
        "binary_archive_url": binary_archive_url,
        "binary_archive_size": binary_archive.stat().st_size,
        "binary_archive_sha256": sha256(binary_archive),
        "source_archive_url": source_archive_url,
        "source_archive_size": source_archive.stat().st_size,
        "source_revision": source_revision,
        "source_archive_sha256": sha256(source_archive),
        "build_recipe_archive_url": build_recipe_archive_url,
        "build_recipe_archive_size": build_recipe_archive.stat().st_size,
        "build_recipe_revision": build_recipe_revision,
        "build_recipe_archive_sha256": sha256(build_recipe_archive),
        "license": license_expression,
        "build_configuration": build_configuration,
        "files": files,
    }
    validate_ffmpeg_release_target(target, target_data)
    manifest.setdefault("targets", {})[target] = target_data
    manifest_path.write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Register a verified LGPL-only FFmpeg bundle for release builds."
    )
    parser.add_argument("--manifest", type=Path, default=Path("packaging/ffmpeg-manifest.json"))
    parser.add_argument(
        "--target",
        required=True,
        choices=("windows-x64", "linux-x64", "macos-arm64", "macos-x86_64"),
    )
    parser.add_argument("--binary-dir", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--binary-archive", type=Path, required=True)
    parser.add_argument("--binary-archive-url", required=True)
    parser.add_argument("--source-archive", type=Path, required=True)
    parser.add_argument("--source-archive-url", required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--build-recipe-archive", type=Path, required=True)
    parser.add_argument("--build-recipe-archive-url", required=True)
    parser.add_argument("--build-recipe-revision", required=True)
    parser.add_argument("--build-configuration", required=True)
    parser.add_argument(
        "--license",
        dest="license_expression",
        choices=("LGPL-2.1-or-later", "LGPL-3.0-or-later"),
        default="LGPL-2.1-or-later",
    )
    args = parser.parse_args()
    register_bundle(
        args.manifest,
        args.target,
        args.binary_dir,
        args.version,
        args.binary_archive,
        args.binary_archive_url,
        args.source_archive,
        args.source_archive_url,
        args.source_revision,
        args.build_recipe_archive,
        args.build_recipe_archive_url,
        args.build_recipe_revision,
        args.build_configuration,
        args.license_expression,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
