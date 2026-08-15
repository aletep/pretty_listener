from __future__ import annotations

import argparse
import json
from pathlib import Path

from release_tools import (
    canonical_json_sha256,
    sha256,
    validate_parakeet_build_receipt,
    validate_parakeet_release_target,
)


TARGETS = (
    "linux-x64-cpu",
    "windows-x64-cpu",
    "macos-arm64-cpu",
    "macos-x64-cpu",
)


def register_runtime(
    manifest_path: Path,
    target: str,
    runtime_dir: Path,
    binary_archive: Path,
    binary_archive_url: str,
    source_archive: Path,
    source_archive_url: str,
    build_configuration: str,
    build_receipt_path: Path,
) -> None:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if target not in TARGETS:
        raise RuntimeError(f"Unsupported Parakeet runtime target: {target}")
    executable = runtime_dir / "bin" / (
        "nemo-speech.exe" if target.startswith("windows-") else "nemo-speech"
    )
    if not executable.is_file():
        raise RuntimeError(f"NeMo-Speech.cpp executable is missing: {executable}")
    files = {}
    runtime_root = runtime_dir.resolve()
    for path in sorted(runtime_dir.rglob("*")):
        if not path.is_file() or path.name == "bundle-manifest.json":
            continue
        try:
            path.resolve().relative_to(runtime_root)
        except ValueError as exc:
            raise RuntimeError(f"Runtime symlink escapes its root: {path}") from exc
        files[path.relative_to(runtime_dir).as_posix()] = {
            "size": path.stat().st_size,
            "sha256": sha256(path),
        }
    library_suffixes = (".so", ".dylib", ".dll")
    if not any(
        relative.lower().endswith(library_suffixes)
        or ".so." in relative.lower()
        for relative in files
    ):
        raise RuntimeError("Parakeet runtime bundle has no native runtime libraries")
    try:
        build_receipt = json.loads(build_receipt_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            f"Parakeet build receipt is missing or invalid: {build_receipt_path}"
        ) from exc
    if not isinstance(build_receipt, dict):
        raise RuntimeError("Parakeet build receipt must be a JSON object")
    validate_parakeet_build_receipt(target, build_receipt)
    expected_archives = {
        "runtime_archive": binary_archive,
        "source_archive": source_archive,
    }
    for label, archive_path in expected_archives.items():
        receipt_archive = build_receipt[label]
        if (
            receipt_archive["name"] != archive_path.name
            or receipt_archive["size"] != archive_path.stat().st_size
            or receipt_archive["sha256"] != sha256(archive_path)
        ):
            raise RuntimeError(
                f"Parakeet {label} does not match its build receipt"
            )
    if build_receipt["runtime_files"] != files:
        raise RuntimeError("Parakeet runtime directory does not match its build receipt")
    target_data = {
        "release_ready": True,
        "binary_archive_url": binary_archive_url,
        "binary_archive_sha256": sha256(binary_archive),
        "source_archive_url": source_archive_url,
        "source_archive_sha256": sha256(source_archive),
        "build_configuration": build_configuration,
        "license": "Apache-2.0",
        "build_receipt": build_receipt,
        "build_receipt_sha256": canonical_json_sha256(build_receipt),
        "files": files,
    }
    validate_parakeet_release_target(target, target_data)
    manifest.setdefault("targets", {})[target] = target_data
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Register a reviewed NeMo-Speech.cpp runtime release bundle."
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=Path("packaging/parakeet-runtime-manifest.json"),
    )
    parser.add_argument("--target", required=True, choices=TARGETS)
    parser.add_argument("--runtime-dir", type=Path, required=True)
    parser.add_argument("--binary-archive", type=Path, required=True)
    parser.add_argument("--binary-archive-url", required=True)
    parser.add_argument("--source-archive", type=Path, required=True)
    parser.add_argument("--source-archive-url", required=True)
    parser.add_argument("--build-configuration", required=True)
    parser.add_argument("--build-receipt", type=Path, required=True)
    args = parser.parse_args()
    register_runtime(
        args.manifest,
        args.target,
        args.runtime_dir,
        args.binary_archive,
        args.binary_archive_url,
        args.source_archive,
        args.source_archive_url,
        args.build_configuration,
        args.build_receipt,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
