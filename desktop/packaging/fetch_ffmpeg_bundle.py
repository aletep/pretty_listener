from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
from pathlib import Path, PurePosixPath
import shutil
import tarfile
import tempfile
from typing import BinaryIO, Iterator
from urllib.request import Request, urlopen
import zipfile

from release_tools import sha256, validate_ffmpeg_release_target, verify_ffmpeg_bundle


@contextmanager
def _local_archive(url: str, supplied: Path | None) -> Iterator[Path]:
    if supplied is not None:
        yield supplied
        return
    suffix = ".zip" if url.casefold().endswith(".zip") else ".tar.xz"
    with tempfile.TemporaryDirectory(prefix="pretty-listener-ffmpeg-") as value:
        destination = Path(value) / f"archive{suffix}"
        request = Request(url, headers={"User-Agent": "Pretty-Listener-release/1"})
        with urlopen(request, timeout=120) as response, destination.open("wb") as handle:
            shutil.copyfileobj(response, handle, length=1024 * 1024)
        yield destination


def _selected_name(member_name: str, expected: set[str]) -> str | None:
    normalized = PurePosixPath(member_name.replace("\\", "/"))
    if normalized.is_absolute() or ".." in normalized.parts:
        raise RuntimeError(f"Unsafe FFmpeg archive member: {member_name}")
    if len(normalized.parts) >= 2 and normalized.parts[-2] == "bin":
        candidate = normalized.name
        if candidate in expected:
            return candidate
    return None


def _extract_zip(archive: Path, staging: Path, expected: set[str]) -> None:
    found: set[str] = set()
    with zipfile.ZipFile(archive) as bundle:
        for info in bundle.infolist():
            selected = _selected_name(info.filename, expected)
            if selected is None:
                continue
            if info.is_dir() or selected in found:
                raise RuntimeError(f"Invalid or duplicate FFmpeg archive member: {selected}")
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode == 0o120000:
                raise RuntimeError(f"FFmpeg archive member is a symlink: {selected}")
            with bundle.open(info) as source, (staging / selected).open("wb") as target:
                shutil.copyfileobj(source, target, length=1024 * 1024)
            found.add(selected)
    if found != expected:
        raise RuntimeError(
            "FFmpeg archive is missing executables: "
            + ", ".join(sorted(expected - found))
        )


def _extract_tar(archive: Path, staging: Path, expected: set[str]) -> None:
    found: set[str] = set()
    with tarfile.open(archive, mode="r:*") as bundle:
        for info in bundle:
            selected = _selected_name(info.name, expected)
            if selected is None:
                continue
            if not info.isfile() or selected in found:
                raise RuntimeError(f"Invalid or duplicate FFmpeg archive member: {selected}")
            source: BinaryIO | None = bundle.extractfile(info)
            if source is None:
                raise RuntimeError(f"Could not read FFmpeg archive member: {selected}")
            with source, (staging / selected).open("wb") as target:
                shutil.copyfileobj(source, target, length=1024 * 1024)
            found.add(selected)
    if found != expected:
        raise RuntimeError(
            "FFmpeg archive is missing executables: "
            + ", ".join(sorted(expected - found))
        )


def fetch_bundle(
    manifest_path: Path,
    target: str,
    output: Path,
    archive: Path | None = None,
) -> dict[str, object]:
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        raise RuntimeError("FFmpeg manifest schema_version must be 1")
    target_data = raw.get("targets", {}).get(target)
    if not isinstance(target_data, dict):
        raise RuntimeError(f"FFmpeg manifest has no target {target}")
    validate_ffmpeg_release_target(target, target_data)
    expected = set(target_data["files"])
    existing = [output / name for name in expected if (output / name).exists()]
    if existing:
        try:
            return verify_ffmpeg_bundle(target, manifest_path, output)
        except RuntimeError as exc:
            raise RuntimeError(
                "FFmpeg output contains an incomplete or changed bundle; "
                "refusing to overwrite it"
            ) from exc

    with _local_archive(str(target_data["binary_archive_url"]), archive) as local:
        expected_archive_size = int(target_data["binary_archive_size"])
        actual_archive_size = local.stat().st_size
        if actual_archive_size != expected_archive_size:
            raise RuntimeError(
                f"FFmpeg archive size mismatch: {actual_archive_size} != "
                f"{expected_archive_size}"
            )
        expected_archive_hash = str(target_data["binary_archive_sha256"]).casefold()
        actual_archive_hash = sha256(local)
        if actual_archive_hash != expected_archive_hash:
            raise RuntimeError(
                f"FFmpeg archive checksum mismatch: {actual_archive_hash} != "
                f"{expected_archive_hash}"
            )
        with tempfile.TemporaryDirectory(prefix="pretty-listener-ffmpeg-stage-") as value:
            staging = Path(value)
            if zipfile.is_zipfile(local):
                _extract_zip(local, staging, expected)
            else:
                _extract_tar(local, staging, expected)
            for filename, expected_hash in target_data["files"].items():
                path = staging / filename
                if sha256(path).casefold() != str(expected_hash).casefold():
                    raise RuntimeError(f"FFmpeg executable checksum mismatch: {filename}")
            output.mkdir(parents=True, exist_ok=True)
            for filename in expected:
                destination = output / filename
                shutil.copy2(staging / filename, destination)
                if not target.startswith("windows-"):
                    destination.chmod(0o755)
    return verify_ffmpeg_bundle(target, manifest_path, output)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Fetch and stage a hash-pinned FFmpeg release bundle."
    )
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    fetch_bundle(args.manifest, args.target, args.output, args.archive)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
