from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from pathlib import Path

_PYAV_METADATA = re.compile(r"^av-[^/]+\.(?:dist|egg)-info$")
_GPL_CODEC_PREFIXES = (
    "libx264",
    "libx265",
    "x264",
    "x265",
)


def _path_parts(value: object) -> tuple[str, ...]:
    normalized = str(value).replace("\\", "/").casefold().strip("/")
    return tuple(part for part in normalized.split("/") if part)


def is_forbidden_pyav_path(value: object) -> bool:
    """Return whether a packaged path belongs to PyAV or its codec payload."""

    parts = _path_parts(value)
    if not parts:
        return False
    if any(
        part in {"av", "av.libs"} or _PYAV_METADATA.fullmatch(part)
        for part in parts
    ):
        return True
    filename = parts[-1]
    return filename.startswith(_GPL_CODEC_PREFIXES)


def verify_no_forbidden_pyav_entries(
    entries: Iterable[Sequence[object]],
) -> None:
    """Fail a PyInstaller analysis if PyAV survived the explicit exclusion."""

    unexpected = sorted(
        {
            str(value)
            for entry in entries
            for value in entry[:2]
            if is_forbidden_pyav_path(value)
        }
    )
    if unexpected:
        raise RuntimeError(
            "Frozen payload contains excluded PyAV/GPL codec entries: "
            + ", ".join(unexpected)
        )


def forbidden_pyav_files(root: Path) -> tuple[Path, ...]:
    if not root.is_dir():
        raise RuntimeError(f"Packaged application directory is missing: {root}")
    return tuple(
        sorted(
            path
            for path in root.rglob("*")
            if is_forbidden_pyav_path(path.relative_to(root))
        )
    )


def verify_no_forbidden_pyav(root: Path) -> None:
    unexpected = forbidden_pyav_files(root)
    if unexpected:
        relative = ", ".join(str(path.relative_to(root)) for path in unexpected)
        raise RuntimeError(
            "PyAV and x264/x265 GPL codec libraries are forbidden in "
            "release payloads: "
            + relative
        )
