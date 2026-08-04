from __future__ import annotations

from dataclasses import asdict, dataclass
import multiprocessing
import os
import sqlite3
import ssl
import subprocess
import sys
from typing import Callable

from . import __version__
from .runtime import app_icon_path, build_capabilities, bundled_tool_path, is_frozen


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

    def to_dict(self) -> dict[str, object]:
        return {
            "version": self.version,
            "frozen": self.frozen,
            "success": self.success,
            "capabilities": self.capabilities,
            "checks": [asdict(check) for check in self.checks],
        }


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


def _check_llama_cpp() -> str:
    import llama_cpp

    supports_offload = getattr(llama_cpp, "llama_supports_gpu_offload", None)
    gpu = bool(supports_offload()) if callable(supports_offload) else False
    expected_accelerator = build_capabilities().builtin_summary_accelerator
    if expected_accelerator in {"metal", "cuda"} and not gpu:
        raise RuntimeError(
            f"build declares {expected_accelerator}, but llama_cpp has no GPU offload"
        )
    return f"llama_cpp loaded, gpu_offload={gpu}"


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
    checks = (
        _run_check("qt", _check_qt),
        _run_check("sqlite", _check_sqlite),
        _run_check("spawn", _check_spawn),
        _run_check("silero", _check_silero),
        _run_check("ctranslate2", _check_ctranslate2),
        _run_check("llama_cpp", _check_llama_cpp),
        _run_check("model_download_runtime", _check_model_download_runtime),
        _run_check("ffmpeg", lambda: _check_tool("ffmpeg")),
        _run_check("ffprobe", lambda: _check_tool("ffprobe")),
        _run_check("audio_backend", _check_audio_backend),
    )
    success = all(check.success for check in checks if check.required)
    return SelfTestReport(
        version=__version__,
        frozen=is_frozen(),
        success=success,
        capabilities=build_capabilities().to_dict(),
        checks=checks,
    )
