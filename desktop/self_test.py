from __future__ import annotations

from dataclasses import asdict, dataclass
import multiprocessing
import os
import sqlite3
import ssl
import subprocess
import sys
from pathlib import Path
from typing import Callable

from . import __version__
from .runtime import (
    app_icon_path,
    build_capabilities,
    bundled_tool_path,
    is_frozen,
    probe_builtin_summary_accelerator,
)


@dataclass(frozen=True)
class SelfTestCheck:
    name: str
    success: bool
    required: bool
    detail: str


@dataclass(frozen=True)
class SelfTestReport:
    version: str
    frozen: bool
    success: bool
    capabilities: dict[str, object]
    checks: tuple[SelfTestCheck, ...]
    cloud_config: dict[str, object] | None = None

    def to_dict(self) -> dict[str, object]:
        result = {
            "version": self.version,
            "frozen": self.frozen,
            "success": self.success,
            "capabilities": self.capabilities,
            "checks": [asdict(check) for check in self.checks],
        }
        if self.cloud_config is not None:
            result["cloud_config"] = self.cloud_config
        return result


def _spawn_probe(value: str) -> str:
    return f"spawn:{value}"


def _run_check(
    name: str,
    callback: Callable[[], str],
    *,
    required: bool = True,
) -> SelfTestCheck:
    try:
        detail = callback()
    except Exception as exc:
        return SelfTestCheck(name, False, required, f"{type(exc).__name__}: {exc}")
    return SelfTestCheck(name, True, required, detail)


def _check_qt() -> str:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import qVersion
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    icon_path = app_icon_path()
    icon = QIcon(str(icon_path))
    if icon.isNull():
        raise RuntimeError(f"application icon is missing or invalid: {icon_path}")
    app.processEvents()
    return f"Qt {qVersion()}, platform={os.environ['QT_QPA_PLATFORM']}, icon={icon_path}"


def _check_sqlite() -> str:
    from .config import data_dir

    data_dir().mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(data_dir() / "self-test.sqlite3") as connection:
        connection.execute("CREATE TABLE IF NOT EXISTS probe (value TEXT NOT NULL)")
        connection.execute("DELETE FROM probe")
        connection.execute("INSERT INTO probe(value) VALUES ('ok')")
        value = connection.execute("SELECT value FROM probe").fetchone()[0]
    (data_dir() / "self-test.sqlite3").unlink(missing_ok=True)
    return f"SQLite {sqlite3.sqlite_version}: {value}"


def _check_spawn() -> str:
    context = multiprocessing.get_context("spawn")
    with context.Pool(processes=1) as pool:
        result = pool.apply(_spawn_probe, ("ok",))
    if result != "spawn:ok":
        raise RuntimeError(f"unexpected worker response: {result}")
    return result


def _check_silero() -> str:
    from .config import SAMPLE_RATE, SAMPLE_WIDTH_BYTES
    from .segmentation import SileroStreamingVad

    detector = SileroStreamingVad()
    decision = detector.process_frame(bytes(960), SAMPLE_RATE, SAMPLE_WIDTH_BYTES)
    if not 0.0 <= decision.speech_probability <= 1.0:
        raise RuntimeError("invalid Silero speech probability")
    return f"Silero ONNX probability={decision.speech_probability:.4f}"


def _check_ctranslate2() -> str:
    import ctranslate2

    return (
        f"CTranslate2 {ctranslate2.__version__}, "
        f"CUDA devices={ctranslate2.get_cuda_device_count()}"
    )


def _check_faster_whisper_runtime() -> str:
    from .faster_whisper_compat import (
        frozen_av_stub_active,
        install_frozen_av_stub,
    )

    install_frozen_av_stub()
    from faster_whisper import WhisperModel
    from faster_whisper import __version__ as faster_whisper_version

    if not callable(WhisperModel):
        raise RuntimeError("faster-whisper model class is unavailable")
    if is_frozen() and not frozen_av_stub_active():
        raise RuntimeError("the frozen PyAV exclusion guard is inactive")
    decoder = "bundled FFmpeg + NumPy PCM" if is_frozen() else "source runtime"
    return f"faster-whisper {faster_whisper_version}, decoder={decoder}"


def _load_cublas_runtime() -> str:
    import ctypes
    from pathlib import Path

    if sys.platform.startswith("win"):
        library_name = "cublas64_12.dll"
        cuda_root = os.environ.get("CUDA_PATH")
        cuda_bin = Path(cuda_root) / "bin" if cuda_root else None
        add_directory = getattr(os, "add_dll_directory", None)
        if cuda_bin is not None and cuda_bin.is_dir() and callable(add_directory):
            with add_directory(str(cuda_bin)):
                ctypes.WinDLL(library_name)
        else:
            ctypes.WinDLL(library_name)
    elif sys.platform.startswith("linux"):
        library_name = "libcublas.so.12"
        ctypes.CDLL(library_name)
    else:
        return "not applicable"
    return library_name


def _ctranslate2_cuda_worker_probe() -> str:
    """Resolve the external CUDA runtime in the same spawn mode used by STT."""

    import ctranslate2

    cublas = _load_cublas_runtime()
    device_count = int(ctranslate2.get_cuda_device_count())
    if device_count <= 0:
        return (
            f"cuBLAS={cublas}, no visible NVIDIA CUDA device; "
            "CPU fallback remains available"
        )
    compute_types = sorted(
        str(value)
        for value in ctranslate2.get_supported_compute_types("cuda", device_index=0)
    )
    return (
        f"CUDA devices={device_count}, cuBLAS={cublas}, "
        f"compute_types={','.join(compute_types)}"
    )


def _check_ctranslate2_cuda_runtime() -> str:
    context = multiprocessing.get_context("spawn")
    with context.Pool(processes=1) as pool:
        result = pool.apply(_ctranslate2_cuda_worker_probe)
    if not isinstance(result, str) or not result:
        raise RuntimeError(f"unexpected CUDA worker response: {result!r}")
    return result


def _llama_cpp_worker_probe(expected_accelerator: str) -> str:
    """Validate llama.cpp and its native backend inside a spawned worker."""

    from .llama_security import (
        install_llama_diskcache_guard,
        llama_diskcache_distribution_available,
        llama_diskcache_guard_active,
    )

    if is_frozen() and llama_diskcache_distribution_available():
        raise RuntimeError(
            "the native release contains the disabled pickle-backed diskcache package"
        )
    install_llama_diskcache_guard()
    import llama_cpp

    if not llama_diskcache_guard_active():
        raise RuntimeError("the llama.cpp persistent disk-cache guard is inactive")

    supports_offload = getattr(llama_cpp, "llama_supports_gpu_offload", None)
    gpu = bool(supports_offload()) if callable(supports_offload) else False
    detected_accelerator = probe_builtin_summary_accelerator()
    if detected_accelerator != expected_accelerator:
        raise RuntimeError(
            f"build declares {expected_accelerator}, but llama_cpp probe reports "
            f"{detected_accelerator}"
        )
    if expected_accelerator == "cuda":
        import ctypes

        library_dir = Path(llama_cpp.__file__).resolve().parent / "lib"
        backend_names = (
            ("ggml-cuda.dll", "libggml-cuda.dll")
            if sys.platform.startswith("win")
            else ("libggml-cuda.so",)
        )
        backend = next(
            (library_dir / name for name in backend_names if (library_dir / name).is_file()),
            None,
        )
        if backend is None:
            raise RuntimeError("llama.cpp CUDA backend library is missing")
        try:
            if sys.platform.startswith("win"):
                ctypes.WinDLL(str(backend))
            else:
                ctypes.CDLL(str(backend))
        except OSError as exc:
            raise RuntimeError(
                f"llama.cpp CUDA backend cannot load its CUDA runtime: {exc}"
            ) from exc
    return (
        f"llama_cpp loaded, gpu_offload={gpu}, "
        f"accelerator={detected_accelerator}, disk_cache=disabled"
    )


def _check_llama_cpp() -> str:
    expected_accelerator = build_capabilities().builtin_summary_accelerator
    if expected_accelerator != "cuda":
        return _llama_cpp_worker_probe(expected_accelerator)
    context = multiprocessing.get_context("spawn")
    with context.Pool(processes=1) as pool:
        result = pool.apply(
            _llama_cpp_worker_probe,
            (expected_accelerator,),
        )
    if not isinstance(result, str) or not result:
        raise RuntimeError(f"unexpected llama.cpp worker response: {result!r}")
    return result


def _check_model_download_runtime() -> str:
    import certifi
    import hf_xet

    certificate = certifi.where()
    if not os.path.isfile(certificate):
        raise RuntimeError(f"CA bundle is missing: {certificate}")
    ssl.create_default_context(cafile=certificate)
    if not callable(getattr(hf_xet, "download_files", None)):
        raise RuntimeError("hf_xet native download function is unavailable")
    return f"hf_xet loaded, CA bundle={certificate}"


def _check_cloud_auth_runtime() -> str:
    import cryptography
    import jwt
    import keyring

    from .auth import OidcAuthClient
    from .cloud import CloudApiClient, CloudConfig
    from .credential_store import SecureCredentialStore

    required = (OidcAuthClient, CloudApiClient, CloudConfig, SecureCredentialStore)
    if not all(callable(value) for value in required):
        raise RuntimeError("cloud authentication classes are unavailable")
    backend = keyring.get_keyring()
    detail = (
        f"PyJWT {jwt.__version__}, cryptography {cryptography.__version__}, "
        f"keyring={type(backend).__module__}.{type(backend).__name__}"
    )
    if is_frozen():
        # Validate and report the effective runtime configuration as well as
        # the bundled provenance recorded on the top-level report. This makes
        # an explicitly enabled diagnostic endpoint override visible and
        # ensures a forbidden inherited override fails the required check.
        config = CloudConfig.from_environment()
        detail += (
            f", cloud_api={config.api_base_url}, "
            f"oidc_issuer={config.oidc_issuer}, "
            f"oidc_client_id={config.oidc_client_id}"
        )
    return detail


def _bundled_cloud_config_metadata() -> dict[str, object]:
    from .cloud import _load_bundled_cloud_config

    config = _load_bundled_cloud_config()
    if config is None:
        raise RuntimeError("bundled production cloud config is missing")
    return {
        "schema_version": 1,
        "api_base_url": config.api_base_url,
        "oidc_issuer": config.oidc_issuer,
        "oidc_client_id": config.oidc_client_id,
    }


def _check_community_diarization() -> str:
    from .community_install import verify_community_install

    report = verify_community_install()
    if not report.get("ready"):
        reasons = report.get("reasons") or ["not installed"]
        raise RuntimeError("; ".join(str(reason) for reason in reasons))
    return (
        "pyannote Community-1 ready, revision="
        f"{report.get('model_revision')}"
    )


def _check_parakeet_runtime_bundle() -> str:
    from .parakeet_install import _bundled_runtime_root, _verify_bundled_runtime

    runtime_root = _bundled_runtime_root()
    files = _verify_bundled_runtime(runtime_root)
    return f"NeMo-Speech.cpp ready, target={runtime_root.name}, files={len(files)}"


def _check_tool(name: str) -> str:
    path = bundled_tool_path(name)
    if path is None:
        raise RuntimeError(f"{name} was not found")
    completed = subprocess.run(
        [str(path), "-version"],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    if completed.returncode != 0:
        raise RuntimeError((completed.stderr or completed.stdout).strip())
    first_line = (completed.stdout or completed.stderr).splitlines()[0]
    return f"{path}: {first_line}"


def _check_audio_backend() -> str:
    from .audio import UnsupportedAudioBackend, create_audio_backend

    backend = create_audio_backend()
    if isinstance(backend, UnsupportedAudioBackend):
        raise RuntimeError(f"unsupported platform: {backend.platform_name}")
    if sys.platform.startswith("linux"):
        missing = [
            tool for tool in ("pactl", "parec") if bundled_tool_path(tool) is None
        ]
        if missing:
            raise RuntimeError("missing PulseAudio tools: " + ", ".join(missing))
    elif sys.platform.startswith("win"):
        import pyaudiowpatch as pyaudio

        if not hasattr(pyaudio, "paWASAPI"):
            raise RuntimeError("PyAudioWPatch has no WASAPI support")
    elif sys.platform == "darwin":
        import CoreAudio  # noqa: F401
        import CoreMedia  # noqa: F401
        import ScreenCaptureKit  # noqa: F401
        import soundcard  # noqa: F401
    return type(backend).__name__


def run_self_test() -> SelfTestReport:
    frozen = is_frozen()
    capabilities = build_capabilities()
    cuda_flavor = capabilities.builtin_summary_accelerator == "cuda"
    bundled_parakeet = frozen and capabilities.bundled_parakeet_runtime
    checks = (
        _run_check("qt", _check_qt),
        _run_check("sqlite", _check_sqlite),
        _run_check("spawn", _check_spawn),
        _run_check("silero", _check_silero),
        _run_check("ctranslate2", _check_ctranslate2),
        _run_check("faster_whisper_runtime", _check_faster_whisper_runtime),
        _run_check(
            "ctranslate2_cuda_runtime",
            _check_ctranslate2_cuda_runtime,
            required=cuda_flavor,
        ),
        _run_check("llama_cpp", _check_llama_cpp),
        _run_check("model_download_runtime", _check_model_download_runtime),
        _run_check("cloud_auth_runtime", _check_cloud_auth_runtime),
        _run_check(
            "community_diarization",
            _check_community_diarization,
            required=False,
        ),
        _run_check(
            "parakeet_runtime_bundle",
            _check_parakeet_runtime_bundle,
            required=bundled_parakeet,
        ),
        _run_check("ffmpeg", lambda: _check_tool("ffmpeg")),
        _run_check("ffprobe", lambda: _check_tool("ffprobe")),
        _run_check("audio_backend", _check_audio_backend),
    )
    success = all(check.success for check in checks if check.required)
    cloud_config = None
    if frozen:
        try:
            cloud_config = _bundled_cloud_config_metadata()
        except Exception:
            # The required cloud_auth_runtime check already records the exact
            # error. Keep report serialization available for release diagnostics.
            pass
    return SelfTestReport(
        version=__version__,
        frozen=frozen,
        success=success,
        capabilities=capabilities.to_dict(),
        checks=checks,
        cloud_config=cloud_config,
    )
