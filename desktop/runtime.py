from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from pathlib import Path
import platform
import shutil
import sys


@dataclass(frozen=True)
class BuildCapabilities:
    platform: str
    architecture: str
    audio_backend: str
    builtin_summary_accelerator: str
    bundled_ffmpeg: bool
    bundled_ffprobe: bool
    bundled_parakeet_runtime: bool = False
    source_revision: str | None = None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def bundle_root() -> Path:
    temporary_root = getattr(sys, "_MEIPASS", None)
    if temporary_root:
        return Path(temporary_root)
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource_path(*parts: str) -> Path:
    return bundle_root().joinpath(*parts)


def app_icon_path() -> Path:
    bundled = resource_path("assets", "pretty-listener.png")
    if bundled.is_file():
        return bundled
    return Path(__file__).resolve().parent / "assets" / "pretty-listener.png"


def bundled_tool_path(name: str) -> Path | None:
    executable_name = f"{name}.exe" if sys.platform.startswith("win") else name
    roots = (
        resource_path("bin"),
        resource_path("resources", "bin"),
        Path(sys.executable).resolve().parent / "bin",
    )
    for root in roots:
        candidate = root / executable_name
        if candidate.is_file():
            return candidate
    system_tool = shutil.which(executable_name)
    return Path(system_tool) if system_tool else None


def probe_builtin_summary_accelerator() -> str:
    """Return the accelerator that the installed llama.cpp binary can use.

    On Linux and Windows the explicit ``ggml-cuda`` backend is the build
    capability.  ``llama_supports_gpu_offload`` cannot be used for that check:
    llama.cpp 0.3.25 returns false when a CUDA build runs on a headless release
    host with no visible GPU.  Device visibility and VRAM are separate runtime
    concerns.  Requiring the named backend also avoids mislabeling Vulkan or HIP
    builds as NVIDIA CUDA.
    """

    try:
        from .llama_security import install_llama_diskcache_guard

        install_llama_diskcache_guard()
        import llama_cpp
    except (ImportError, OSError, RuntimeError):
        return "cpu"

    if sys.platform.startswith(("linux", "win")):
        module_file = getattr(llama_cpp, "__file__", None)
        if not module_file:
            return "cpu"
        library_dir = Path(module_file).resolve().parent / "lib"
        cuda_library_names = (
            "ggml-cuda.dll",
            "libggml-cuda.so",
            "libggml-cuda.dylib",
        )
        if any((library_dir / name).is_file() for name in cuda_library_names):
            return "cuda"
        return "cpu"
    if sys.platform == "darwin":
        supports_offload = getattr(llama_cpp, "llama_supports_gpu_offload", None)
        try:
            if callable(supports_offload) and supports_offload():
                return "metal"
        except (OSError, RuntimeError):
            pass
    return "cpu"


def build_capabilities() -> BuildCapabilities:
    metadata_path = resource_path("build-capabilities.json")
    if metadata_path.is_file():
        try:
            raw = json.loads(metadata_path.read_text(encoding="utf-8"))
            raw_source_revision = raw.get("source_revision")
            return BuildCapabilities(
                platform=str(raw["platform"]),
                architecture=str(raw["architecture"]),
                audio_backend=str(raw["audio_backend"]),
                builtin_summary_accelerator=str(
                    raw.get("builtin_summary_accelerator") or "cpu"
                ),
                bundled_ffmpeg=bool(raw.get("bundled_ffmpeg")),
                bundled_ffprobe=bool(raw.get("bundled_ffprobe")),
                bundled_parakeet_runtime=bool(
                    raw.get("bundled_parakeet_runtime")
                ),
                source_revision=(
                    raw_source_revision
                    if isinstance(raw_source_revision, str)
                    else None
                ),
            )
        except (KeyError, OSError, TypeError, ValueError, json.JSONDecodeError):
            pass

    if sys.platform.startswith("win"):
        audio_backend = "WASAPI"
    elif sys.platform == "darwin":
        audio_backend = "CoreAudio + ScreenCaptureKit"
    elif sys.platform.startswith("linux"):
        audio_backend = "PulseAudio"
    else:
        audio_backend = "unsupported"
    accelerator = probe_builtin_summary_accelerator()
    return BuildCapabilities(
        platform=sys.platform,
        architecture=platform.machine() or "unknown",
        audio_backend=audio_backend,
        builtin_summary_accelerator=accelerator,
        bundled_ffmpeg=bundled_tool_path("ffmpeg") is not None,
        bundled_ffprobe=bundled_tool_path("ffprobe") is not None,
        bundled_parakeet_runtime=any(
            resource_path("parakeet-runtime").glob("*/bundle-manifest.json")
        ),
    )
