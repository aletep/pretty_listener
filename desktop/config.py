from __future__ import annotations

import ctypes
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

APP_NAME = "Pretty Listener"
APP_ID = "pretty_listener"

SAMPLE_RATE = 16_000
CHANNELS = 1
SAMPLE_WIDTH_BYTES = 2
FRAME_MS = 30
VAD_MODE = 2
SILERO_SPEECH_THRESHOLD = 0.5
SILERO_SILENCE_THRESHOLD = 0.35
SILERO_WINDOW_SAMPLES = 512
SILERO_CONTEXT_SAMPLES = 64
PRE_ROLL_MS = 300
SILENCE_END_MS = 1_500
START_VOICED_FRAMES = 3
MIN_VOICE_RMS = 0.01
SELF_VOICE_RMS_MARGIN = 0.02
NOISE_FLOOR_ALPHA = 0.05
DEVICE_RECONCILE_SECONDS = 2.0
ACTIVITY_IDLE_SECONDS = 1.5

TRANSCRIPTION_BACKEND_FASTER_WHISPER = "faster-whisper"
TRANSCRIPTION_BACKEND_NEMO_SPEECH = "nemo-speech"


@dataclass(frozen=True)
class TranscriptionModelSpec:
    model_id: str
    label: str
    backend: str
    memory_mb: int
    download_mb: int
    worker_cap: int
    supports_cuda: bool = True


TRANSCRIPTION_MODEL_SPECS = (
    TranscriptionModelSpec(
        "tiny", "tiny", TRANSCRIPTION_BACKEND_FASTER_WHISPER, 700, 80, 6
    ),
    TranscriptionModelSpec(
        "base", "base", TRANSCRIPTION_BACKEND_FASTER_WHISPER, 1_100, 150, 4
    ),
    TranscriptionModelSpec(
        "small", "small", TRANSCRIPTION_BACKEND_FASTER_WHISPER, 2_200, 500, 3
    ),
    TranscriptionModelSpec(
        "medium", "medium", TRANSCRIPTION_BACKEND_FASTER_WHISPER, 5_200, 1_500, 2
    ),
    TranscriptionModelSpec(
        "turbo", "turbo", TRANSCRIPTION_BACKEND_FASTER_WHISPER, 6_500, 1_600, 1
    ),
    TranscriptionModelSpec(
        "parakeet",
        "Parakeet TDT v3 Q8",
        TRANSCRIPTION_BACKEND_NEMO_SPEECH,
        1_400,
        700,
        1,
        supports_cuda=False,
    ),
    TranscriptionModelSpec(
        "large", "large", TRANSCRIPTION_BACKEND_FASTER_WHISPER, 8_500, 3_100, 1
    ),
)
DEFAULT_MODEL_SIZE = "parakeet"
DEFAULT_LIVE_MODEL_SIZE = "turbo"
DEFAULT_DEVICE = "cpu"
DEFAULT_COMPUTE_TYPE = "int8"
MODEL_CHOICES = tuple(spec.model_id for spec in TRANSCRIPTION_MODEL_SPECS)
LIVE_MODEL_CHOICES = tuple(
    spec.model_id
    for spec in TRANSCRIPTION_MODEL_SPECS
    if spec.backend == TRANSCRIPTION_BACKEND_FASTER_WHISPER
)
_TRANSCRIPTION_MODEL_BY_ID = {
    spec.model_id: spec for spec in TRANSCRIPTION_MODEL_SPECS
}

MEMORY_RESERVE_MB = 3_072
LARGE_MODEL_MEMORY_RESERVE_MB = 6_144
MEMORY_GUARD_BUFFER_MB = 1_024
TRANSCRIPTION_MODEL_MEMORY_MB = {
    spec.model_id: spec.memory_mb for spec in TRANSCRIPTION_MODEL_SPECS
}
TRANSCRIPTION_MODEL_DOWNLOAD_MB = {
    spec.model_id: spec.download_mb for spec in TRANSCRIPTION_MODEL_SPECS
}
TRANSCRIPTION_MODEL_WORKER_CAPS = {
    spec.model_id: spec.worker_cap for spec in TRANSCRIPTION_MODEL_SPECS
}


def transcription_model_spec(model_size: str | None = None) -> TranscriptionModelSpec:
    model_id = (model_size or DEFAULT_MODEL_SIZE).strip().lower()
    return _TRANSCRIPTION_MODEL_BY_ID.get(
        model_id,
        _TRANSCRIPTION_MODEL_BY_ID[DEFAULT_MODEL_SIZE],
    )


def _cpu_worker_count(minimum: int = 1) -> int:
    cpu_count = os.cpu_count() or 2
    return max(minimum, cpu_count // 2)


def _normalized_model_size(model_size: str | None) -> str:
    if not model_size:
        return DEFAULT_MODEL_SIZE
    normalized = model_size.strip().lower()
    return normalized if normalized in TRANSCRIPTION_MODEL_MEMORY_MB else "large"


def _env_worker_limit() -> int | None:
    override = os.environ.get("PRETTY_LISTENER_TRANSCRIPTION_WORKERS")
    if not override:
        return None
    try:
        value = int(override)
    except ValueError:
        return None
    return value if value > 0 else None


def unsafe_transcription_workers_allowed() -> bool:
    return os.environ.get("PRETTY_LISTENER_ALLOW_UNSAFE_WORKERS") == "1"


def available_memory_mb() -> int | None:
    if sys.platform.startswith("win"):
        return _windows_available_memory_mb()
    if sys.platform == "darwin":
        return _macos_available_memory_mb()
    return _linux_available_memory_mb()


def _linux_available_memory_mb() -> int | None:
    try:
        with Path("/proc/meminfo").open("r", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("MemAvailable:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        return max(0, int(parts[1]) // 1024)
    except OSError:
        return None
    except ValueError:
        return None
    return None


def _windows_available_memory_mb() -> int | None:
    class MemoryStatusEx(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    status = MemoryStatusEx()
    status.dwLength = ctypes.sizeof(status)
    try:
        success = ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    except Exception:
        return None
    if not success:
        return None
    return max(0, int(status.ullAvailPhys // (1024 * 1024)))


def _macos_available_memory_mb() -> int | None:
    try:
        completed = subprocess.run(
            ["vm_stat"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    page_size_match = re.search(r"page size of (\d+) bytes", completed.stdout)
    if page_size_match is None:
        return None
    page_size = int(page_size_match.group(1))
    page_counts: dict[str, int] = {}
    for line in completed.stdout.splitlines():
        match = re.match(r"([^:]+):\s+(\d+)\.", line.strip())
        if match is not None:
            page_counts[match.group(1)] = int(match.group(2))
    available_pages = sum(
        page_counts.get(name, 0)
        for name in ("Pages free", "Pages inactive", "Pages speculative")
    )
    return max(0, available_pages * page_size // (1024 * 1024))


def transcription_model_memory_mb(model_size: str | None) -> int:
    model = _normalized_model_size(model_size)
    return TRANSCRIPTION_MODEL_MEMORY_MB[model]


def transcription_model_download_mb(model_size: str | None) -> int:
    model = _normalized_model_size(model_size)
    return TRANSCRIPTION_MODEL_DOWNLOAD_MB[model]


def transcription_memory_reserve_mb(model_size: str | None) -> int:
    model = _normalized_model_size(model_size)
    if model in {"medium", "turbo", "large"}:
        return LARGE_MODEL_MEMORY_RESERVE_MB
    return MEMORY_RESERVE_MB


def _runtime_device(runtime: object | None) -> str:
    return str(getattr(runtime, "device", "") or "").lower()


def memory_safe_worker_count(
    model_size: str | None = None,
    available_memory_mb_value: int | None = None,
    runtime: object | None = None,
) -> int:
    model = _normalized_model_size(model_size)
    cpu_workers = _cpu_worker_count(minimum=1)
    if unsafe_transcription_workers_allowed():
        workers = _cpu_worker_count(minimum=2)
    elif _runtime_device(runtime) == "cuda":
        workers = 1
    else:
        model_cap = TRANSCRIPTION_MODEL_WORKER_CAPS[model]
        memory_per_worker = TRANSCRIPTION_MODEL_MEMORY_MB[model]
        if available_memory_mb_value is None:
            available_memory_mb_value = available_memory_mb()
        if available_memory_mb_value is None:
            memory_workers = 1 if model in {"medium", "turbo", "large"} else model_cap
        else:
            usable_memory = available_memory_mb_value - transcription_memory_reserve_mb(model)
            memory_workers = max(1, usable_memory // memory_per_worker)
        workers = max(1, min(cpu_workers, model_cap, memory_workers))
    env_limit = _env_worker_limit()
    if env_limit is not None:
        workers = min(workers, env_limit)
    if model == "parakeet":
        workers = 1
    return max(1, workers)


def transcription_submit_memory_required_mb(
    model_size: str | None,
    runtime: object | None = None,
) -> int:
    if _runtime_device(runtime) == "cuda":
        return MEMORY_GUARD_BUFFER_MB
    return transcription_model_memory_mb(model_size) + MEMORY_GUARD_BUFFER_MB


def transcription_worker_count(
    model_size: str | None = None,
    runtime: object | None = None,
    user_limit: int | None = None,
) -> int:
    model = _normalized_model_size(model_size)
    # A worker process owns its own model instance. Multiple workers on the
    # same CUDA device duplicate the full Whisper model in VRAM and can turn a
    # previously saved CPU limit into an immediate GPU OOM. Keep one process
    # per selected CUDA device even when the user/environment requested more.
    if _runtime_device(runtime) == "cuda":
        return 1
    if user_limit is not None:
        try:
            workers = int(user_limit)
        except (TypeError, ValueError):
            workers = 0
        if workers > 0:
            env_limit = _env_worker_limit()
            if env_limit is not None:
                workers = min(workers, env_limit)
            if model == "parakeet":
                workers = 1
            return max(1, min(workers, os.cpu_count() or 1))
    workers = memory_safe_worker_count(model, runtime=runtime)
    return max(1, workers)


TRANSCRIPTION_WORKERS = transcription_worker_count()


def data_dir() -> Path:
    override = os.environ.get("PRETTY_LISTENER_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Local"
        return root / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    base = os.environ.get("XDG_DATA_HOME")
    if base:
        root = Path(base)
    else:
        root = Path.home() / ".local" / "share"
    return root / APP_ID


def database_path() -> Path:
    return data_dir() / "transcripts.sqlite3"


def log_path() -> Path:
    return data_dir() / "logs" / "pretty-listener.log"
