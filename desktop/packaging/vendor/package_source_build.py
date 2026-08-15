from __future__ import annotations

import argparse
import json
import os
from pathlib import Path, PurePosixPath
import stat
import tarfile


def create_archive(
    source: Path,
    output: Path,
    root_name: str,
    source_date_epoch: int,
) -> None:
    source = source.resolve()
    if not source.is_dir():
        raise RuntimeError(f"Archive source directory is missing: {source}")
    if PurePosixPath(root_name).name != root_name or root_name in {"", ".", ".."}:
        raise RuntimeError(f"Invalid archive root name: {root_name}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(output, mode="w:xz", preset=9) as bundle:
        root_info = tarfile.TarInfo(root_name)
        root_info.type = tarfile.DIRTYPE
        root_info.mode = 0o755
        _normalize(root_info, source_date_epoch)
        bundle.addfile(root_info)
        for path in sorted(source.rglob("*"), key=lambda item: item.as_posix()):
            relative = path.relative_to(source)
            archive_name = PurePosixPath(root_name, *relative.parts).as_posix()
            if path.is_symlink():
                try:
                    path.resolve(strict=True).relative_to(source)
                except (OSError, ValueError) as exc:
                    raise RuntimeError(f"Archive symlink escapes its root: {path}") from exc
            info = bundle.gettarinfo(str(path), arcname=archive_name)
            _normalize(info, source_date_epoch)
            if info.isfile():
                info.mode = 0o755 if path.stat().st_mode & stat.S_IXUSR else 0o644
                with path.open("rb") as handle:
                    bundle.addfile(info, handle)
            else:
                if info.isdir():
                    info.mode = 0o755
                bundle.addfile(info)


def _normalize(info: tarfile.TarInfo, source_date_epoch: int) -> None:
    info.uid = 0
    info.gid = 0
    info.uname = "root"
    info.gname = "root"
    info.mtime = source_date_epoch
    info.pax_headers = {}


def write_receipt(
    output: Path,
    *,
    target: str,
    source_revision: str,
    ggml_revision: str,
    sentencepiece_revision: str,
    source_date_epoch: int,
    builder_image: str,
    build_configuration: str,
    runtime_archive: Path,
    source_archive: Path,
    runtime_dir: Path,
    toolchain: dict[str, str],
) -> None:
    import hashlib

    def digest(path: Path) -> str:
        value = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                value.update(chunk)
        return value.hexdigest()

    runtime_root = runtime_dir.resolve()
    if not runtime_root.is_dir():
        raise RuntimeError(f"Runtime receipt directory is missing: {runtime_dir}")
    runtime_files: dict[str, dict[str, object]] = {}
    for path in sorted(runtime_root.rglob("*")):
        if not path.is_file():
            continue
        try:
            path.resolve(strict=True).relative_to(runtime_root)
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"Runtime receipt path escapes its root: {path}") from exc
        runtime_files[path.relative_to(runtime_root).as_posix()] = {
            "size": path.stat().st_size,
            "sha256": digest(path),
        }
    if not runtime_files:
        raise RuntimeError("Runtime receipt directory has no files")

    receipt = {
        "schema_version": 1,
        "target": target,
        "runtime_source_revision": source_revision,
        "ggml_source_revision": ggml_revision,
        "sentencepiece_source_revision": sentencepiece_revision,
        "source_date_epoch": source_date_epoch,
        "builder_image": builder_image,
        "build_configuration": build_configuration,
        "toolchain": toolchain,
        "runtime_files": runtime_files,
        "runtime_archive": {
            "name": runtime_archive.name,
            "size": runtime_archive.stat().st_size,
            "sha256": digest(runtime_archive),
        },
        "source_archive": {
            "name": source_archive.name,
            "size": source_archive.stat().st_size,
            "sha256": digest(source_archive),
        },
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    archive_parser = subparsers.add_parser("archive")
    archive_parser.add_argument("--source", type=Path, required=True)
    archive_parser.add_argument("--output", type=Path, required=True)
    archive_parser.add_argument("--root-name", required=True)
    archive_parser.add_argument("--source-date-epoch", type=int, required=True)
    receipt_parser = subparsers.add_parser("receipt")
    receipt_parser.add_argument("--output", type=Path, required=True)
    receipt_parser.add_argument("--target", required=True)
    receipt_parser.add_argument("--source-revision", required=True)
    receipt_parser.add_argument("--ggml-revision", required=True)
    receipt_parser.add_argument("--sentencepiece-revision", required=True)
    receipt_parser.add_argument("--source-date-epoch", type=int, required=True)
    receipt_parser.add_argument("--builder-image", required=True)
    receipt_parser.add_argument("--build-configuration", required=True)
    receipt_parser.add_argument("--runtime-archive", type=Path, required=True)
    receipt_parser.add_argument("--source-archive", type=Path, required=True)
    receipt_parser.add_argument("--runtime-dir", type=Path, required=True)
    receipt_parser.add_argument("--toolchain-json", required=True)
    args = parser.parse_args()
    if args.command == "archive":
        create_archive(
            args.source,
            args.output,
            args.root_name,
            args.source_date_epoch,
        )
    else:
        toolchain = json.loads(args.toolchain_json)
        if not isinstance(toolchain, dict) or not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in toolchain.items()
        ):
            raise RuntimeError("Toolchain receipt must be a string-to-string JSON object")
        write_receipt(
            args.output,
            target=args.target,
            source_revision=args.source_revision,
            ggml_revision=args.ggml_revision,
            sentencepiece_revision=args.sentencepiece_revision,
            source_date_epoch=args.source_date_epoch,
            builder_image=args.builder_image,
            build_configuration=args.build_configuration,
            runtime_archive=args.runtime_archive,
            source_archive=args.source_archive,
            runtime_dir=args.runtime_dir,
            toolchain=toolchain,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
