from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import TypeVar


_NVIDIA_RUNTIME_PREFIXES = (
    "cublas",
    "cudart",
    "cudnn",
    "cufile",
    "cufft",
    "cupti",
    "curand",
    "cusolver",
    "cusparse",
    "libcublas",
    "libcuda.",
    "libcudart",
    "libcudnn",
    "libcufile",
    "libcufft",
    "libcupti",
    "libcurand",
    "libcusolver",
    "libcusparse",
    "libnvjitlink",
    "libnvfatbin",
    "libnvblas",
    "libnvinfer",
    "libnpp",
    "libnccl",
    "libnvidia",
    "libnvjpeg",
    "libnvonnxparser",
    "libnvptxcompiler",
    "libnvrtc",
    "nccl",
    "npp",
    "nvcuda",
    "nvfatbin",
    "nvblas",
    "nvinfer",
    "nvjitlink",
    "nvjpeg",
    "nvonnxparser",
    "nvptxcompiler",
    "nvrtc",
)

BinaryEntry = TypeVar("BinaryEntry", bound=Sequence[object])


def is_external_nvidia_runtime_path(value: object) -> bool:
    name = Path(str(value)).name.lower()
    return name.startswith(_NVIDIA_RUNTIME_PREFIXES)


def without_external_nvidia_runtime(
    entries: Iterable[BinaryEntry],
) -> list[BinaryEntry]:
    """Keep CUDA backends, but exclude NVIDIA's separately supplied runtime.

    PyInstaller binary entries store the destination and source path in their first
    two fields.  Checking both also covers a renamed destination.
    """

    return [
        entry
        for entry in entries
        if not any(is_external_nvidia_runtime_path(value) for value in entry[:2])
    ]


def external_nvidia_runtime_files(root: Path) -> tuple[Path, ...]:
    if not root.is_dir():
        raise RuntimeError(f"Packaged application directory is missing: {root}")
    return tuple(
        sorted(
            path
            for path in root.rglob("*")
            if (path.is_file() or path.is_symlink())
            and is_external_nvidia_runtime_path(path)
        )
    )


def verify_no_external_nvidia_runtime(root: Path) -> None:
    unexpected = external_nvidia_runtime_files(root)
    if unexpected:
        relative = ", ".join(str(path.relative_to(root)) for path in unexpected)
        raise RuntimeError(
            "NVIDIA runtime libraries must remain an external prerequisite: "
            + relative
        )
