from __future__ import annotations

import concurrent.futures
import math
import multiprocessing
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import wave
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib import parse

from .config import (
    DEFAULT_COMPUTE_TYPE,
    DEFAULT_DEVICE,
    DEFAULT_MODEL_SIZE,
    SAMPLE_WIDTH_BYTES,
    MODEL_CHOICES,
    data_dir,
    transcription_worker_count,
)
from .diagnostics import get_logger
from .model_download import (
    ModelDownloadProgress,
    ModelDownloadRequest,
    download_model_request,
)
from .models import (
    AudioBatch,
    ModelLoadProgress,
    ProcessingKind,
    ProcessingProgress,
    SpeakerAssignmentPlan,
    SpeakerTurn,
    TranscribedTurnResult,
    TranscriptionResult,
)
from .speaker_turns import SpeakerTurnAnalyzer, SpeakerTurnCoalescer
from .voiceprint import extract_voiceprint

_MODEL = None
_MODEL_KEY: tuple[str, str, str, int] | None = None

CUDA_MODEL_MEMORY_MB = {
    "tiny": 900,
    "base": 1_400,
    "small": 2_800,
    "medium": 5_600,
    "turbo": 7_000,
    "large": 9_500,
}
CUDA_MEMORY_RESERVE_MB = 1_024
# Int8 weights are materially smaller, but kernels and workspace still need a
# reserve. This conservative ratio prevents Auto from selecting a nearly full
# GPU merely because an int8 compute type exists.
CUDA_QUANTIZED_MEMORY_RATIO = 0.62
WHISPER_MODEL_ALLOW_PATTERNS = [
    "config.json",
    "preprocessor_config.json",
    "model.bin",
    "tokenizer.json",
    "vocabulary.*",
]
PROXY_ENV_NAMES = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)

ATTRIBUTED_MAX_NEAREST_GAP_SECONDS = 1.0
ATTRIBUTED_CONTEXT_RECOVERY_GAP_SECONDS = 3.0
ATTRIBUTED_WORD_CHAIN_GAP_SECONDS = 1.5
ATTRIBUTED_MAX_GROUP_DURATION_SECONDS = 30.0
TRANSCRIPTION_BEAM_SIZE = 2
MAX_ATTRIBUTED_MEDIA_SECONDS = 300.0
MAX_TIMED_MEDIA_CHUNK_SECONDS = 30.0
DEFAULT_TIMED_MEDIA_CORE_SECONDS = 28.0
DEFAULT_TIMED_MEDIA_CONTEXT_SECONDS = 1.0
TIMED_MEDIA_SEAM_DEDUP_SECONDS = 0.2
TIMED_MEDIA_WORD_TIMESTAMP_TOLERANCE_SECONDS = 0.05


def should_use_attributed_media(
    turns: Sequence[SpeakerTurn],
    duration_seconds: float,
) -> bool:
    return (
        bool(turns)
        and 0.0 < duration_seconds <= MAX_ATTRIBUTED_MEDIA_SECONDS
        and all(
            turn.audio_path is not None
            and turn.audio_start_seconds is not None
            and turn.audio_end_seconds is not None
            for turn in turns
        )
    )


def should_use_attributed_chunks(
    turns: Sequence[SpeakerTurn],
    duration_seconds: float,
) -> bool:
    """Return whether a long import can use speaker-neutral chunk decoding."""

    return (
        bool(turns)
        and math.isfinite(duration_seconds)
        and duration_seconds > MAX_ATTRIBUTED_MEDIA_SECONDS
        and all(
            turn.audio_path is not None
            and turn.audio_start_seconds is not None
            and turn.audio_end_seconds is not None
            for turn in turns
        )
    )


@dataclass(frozen=True)
class WhisperRuntime:
    device: str = DEFAULT_DEVICE
    compute_type: str = DEFAULT_COMPUTE_TYPE
    device_index: int = 0
    label: str = "CPU · int8"
    reason: str = "CPU fallback"


def parakeet_runtime_descriptor() -> WhisperRuntime:
    """Return a startup-safe UI descriptor without resolving/installing files."""

    return WhisperRuntime(
        device="cpu",
        compute_type="q8_0",
        device_index=0,
        label="CPU · Parakeet Q8",
        reason="NeMo-Speech offline backend; the pinned runtime is checked on use",
    )


def _is_parakeet_model(model_size: str | None) -> bool:
    return str(model_size or "").strip().casefold() == "parakeet"


@dataclass(frozen=True)
class TimedWordToken:
    """One speaker-neutral Whisper word on the media-file clock."""

    started_at: float
    ended_at: float
    text: str

    def to_dict(self) -> dict[str, object]:
        return {
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "text": self.text,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, object]) -> "TimedWordToken":
        return cls(
            started_at=_finite_artifact_number(
                value.get("started_at"), "word.started_at"
            ),
            ended_at=_finite_artifact_number(value.get("ended_at"), "word.ended_at"),
            text=_artifact_string(value.get("text"), "word.text"),
        )


@dataclass(frozen=True)
class TimedWordTranscript:
    """Serializable, speaker-neutral result of one whole-file Whisper decode."""

    audio_path: str
    duration_seconds: float
    words: tuple[TimedWordToken, ...]
    recognized_at: float
    language: str | None
    language_probability: float | None
    schema_version: int = 1

    def to_dict(self) -> dict[str, object]:
        _validate_timed_word_transcript(self)
        return {
            "schema_version": self.schema_version,
            "audio_path": self.audio_path,
            "duration_seconds": self.duration_seconds,
            "recognized_at": self.recognized_at,
            "language": self.language,
            "language_probability": self.language_probability,
            "words": [word.to_dict() for word in self.words],
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, object]) -> "TimedWordTranscript":
        schema_version = value.get("schema_version")
        if isinstance(schema_version, bool) or schema_version != 1:
            raise ValueError(
                f"Unsupported timed-word transcript schema: {schema_version!r}."
            )
        raw_words = value.get("words")
        if not isinstance(raw_words, list):
            raise ValueError("Timed-word transcript words must be a list.")
        words: list[TimedWordToken] = []
        for index, raw_word in enumerate(raw_words):
            if not isinstance(raw_word, Mapping):
                raise ValueError(f"Timed-word transcript word {index} must be an object.")
            words.append(TimedWordToken.from_dict(raw_word))
        raw_language = value.get("language")
        if raw_language is not None and not isinstance(raw_language, str):
            raise ValueError("Timed-word transcript language must be a string or null.")
        raw_probability = value.get("language_probability")
        transcript = cls(
            audio_path=_artifact_string(value.get("audio_path"), "audio_path"),
            duration_seconds=_finite_artifact_number(
                value.get("duration_seconds"), "duration_seconds"
            ),
            words=tuple(words),
            recognized_at=_finite_artifact_number(
                value.get("recognized_at"), "recognized_at"
            ),
            language=raw_language,
            language_probability=(
                None
                if raw_probability is None
                else _finite_artifact_number(
                    raw_probability, "language_probability"
                )
            ),
        )
        _validate_timed_word_transcript(transcript)
        return transcript


@dataclass(frozen=True)
class TimedMediaDecodeWindow:
    """One core interval and the padded interval decoded for that core."""

    core_start: float
    core_end: float
    decode_start: float
    decode_end: float


class ChunkedTimedMediaDecodeError(RuntimeError):
    """A window failed, so its partial transcript must be discarded."""

    def __init__(
        self,
        message: str,
        window_index: int = 0,
        total_windows: int = 0,
        window: TimedMediaDecodeWindow | None = None,
    ) -> None:
        super().__init__(message)
        self.window_index = window_index
        self.total_windows = total_windows
        self.window = window


@dataclass(frozen=True)
class CudaDeviceInfo:
    index: int
    name: str
    memory_total_mb: int | None
    uuid: str | None = None
    physical_index: int | None = None
    memory_free_mb: int | None = None


@dataclass(frozen=True)
class CudaRuntimeProbe:
    device_count: int
    compute_type: str | None = None
    error: str | None = None
    supported_compute_types: frozenset[str] = frozenset()

    @property
    def available(self) -> bool:
        return self.device_count > 0 and self.compute_type is not None and self.error is None


@dataclass(frozen=True)
class WhisperDeviceChoice:
    id: str
    label: str
    enabled: bool = True
    device_mode: str = "auto"
    device_index: int | None = None
    reason: str = ""
    physical_index: int | None = None


def resolve_whisper_runtime(
    model_size: str = DEFAULT_MODEL_SIZE,
    device_preference: str = "auto",
    device_index: int | None = None,
) -> WhisperRuntime:
    if _is_parakeet_model(model_size):
        return parakeet_runtime_descriptor()
    preference = (device_preference or "auto").strip().lower()
    if preference == "cpu":
        return WhisperRuntime(reason="CPU selected in settings")
    if preference == "cuda":
        return _resolve_cuda_runtime(model_size, device_index=device_index, forced=True)
    return _resolve_cuda_runtime(model_size, device_index=None, forced=False)


def list_whisper_devices() -> list[WhisperDeviceChoice]:
    choices = [
        WhisperDeviceChoice(
            id="auto",
            label="Авто",
            enabled=True,
            device_mode="auto",
            reason="Выбрать лучший CUDA GPU, иначе CPU",
        ),
        WhisperDeviceChoice(
            id="cpu",
            label="CPU",
            enabled=True,
            device_mode="cpu",
            reason="Принудительно использовать CPU/int8",
        ),
    ]
    first_probe = _probe_cuda_runtime()
    physical_devices = _query_cuda_devices()
    if first_probe.device_count > 0:
        cuda_devices = _logical_cuda_devices(first_probe.device_count, physical_devices)
        probes = {
            index: (
                first_probe
                if index == 0
                else _probe_cuda_runtime(device_index=index)
            )
            for index in range(first_probe.device_count)
        }
    else:
        # Keep an NVIDIA GPU visible as a diagnostic row even when CTranslate2
        # cannot initialize CUDA. It must not be selectable in that state.
        cuda_devices = physical_devices
        probes = {device.index: first_probe for device in cuda_devices}
    for device in cuda_devices:
        probe = probes[device.index]
        memory = (
            ""
            if device.memory_total_mb is None
            else f" · {device.memory_total_mb // 1024} GB VRAM"
        )
        mapping = _cuda_device_mapping_reason(device)
        if probe.available:
            reason = f"CTranslate2 CUDA backend · {probe.compute_type}"
            if mapping:
                reason = f"{reason}; {mapping}"
        else:
            reason = _cuda_unavailable_reason(probe, nvidia_detected=True)
        choices.append(
            WhisperDeviceChoice(
                id=f"cuda:{device.index}",
                label=f"CUDA {device.index}: {device.name}{memory}",
                enabled=probe.available,
                device_mode="cuda",
                device_index=device.index,
                reason=reason,
                physical_index=getattr(device, "physical_index", None),
            )
        )
    for index, line in enumerate(_unsupported_gpu_lines()):
        choices.append(
            WhisperDeviceChoice(
                id=f"unsupported:{index}",
                label=f"{line} · не поддерживается",
                enabled=False,
                device_mode="unsupported",
                reason="faster-whisper/CTranslate2 в этом шаге поддерживает CPU и CUDA",
            )
        )
    return choices


def list_nvidia_devices() -> list[WhisperDeviceChoice]:
    """List logical NVIDIA devices independently of the CTranslate2 runtime.

    Summary acceleration uses llama.cpp and must remain selectable when the
    separate STT CUDA runtime is unavailable. The returned indices always
    refer to CUDA logical ordinals; physical metadata is attached only when it
    can be mapped through ``CUDA_VISIBLE_DEVICES``.
    """

    physical_devices = _query_cuda_devices()
    logical_uuids = _query_cuda_driver_inventory()
    count = len(logical_uuids)
    if count <= 0:
        # A driver probe can be unavailable in a restricted environment. Keep
        # a conservative nvidia-smi fallback for the common one/multi-GPU case,
        # but never invent entries from an invalid visibility token.
        raw_mask = os.environ.get("CUDA_VISIBLE_DEVICES")
        if raw_mask is None:
            count = len(physical_devices)
        else:
            count = 0
            for token in raw_mask.split(","):
                normalized = token.strip()
                if not normalized or normalized == "-1":
                    break
                if normalized.isdigit() or normalized.startswith(("GPU-", "MIG-")):
                    count += 1
                    continue
                break
    if count <= 0:
        return []
    logical_devices = _logical_cuda_devices(count, physical_devices)
    choices: list[WhisperDeviceChoice] = []
    for device in logical_devices:
        memory = (
            ""
            if device.memory_total_mb is None
            else f" · {device.memory_total_mb // 1024} GB VRAM"
        )
        choices.append(
            WhisperDeviceChoice(
                id=f"cuda:{device.index}",
                label=f"CUDA {device.index}: {device.name}{memory}",
                device_mode="cuda",
                device_index=device.index,
                reason=(
                    "NVIDIA CUDA device"
                    + (
                        f"; {_cuda_device_mapping_reason(device)}"
                        if _cuda_device_mapping_reason(device)
                        else ""
                    )
                ),
                physical_index=device.physical_index,
            )
        )
    return choices


def _resolve_cuda_runtime(
    model_size: str,
    device_index: int | None,
    forced: bool,
) -> WhisperRuntime:
    logger = get_logger()
    first_probe = _probe_cuda_runtime()
    cuda_count = first_probe.device_count
    physical_devices = _query_cuda_devices()
    if cuda_count <= 0:
        unsupported = _unsupported_gpu_summary()
        reason = _cuda_unavailable_reason(
            first_probe,
            nvidia_detected=bool(physical_devices),
        )
        if unsupported:
            reason = f"{reason} Unsupported GPU detected: {unsupported}."
        if forced:
            reason = f"Selected CUDA device is not available; {reason}"
        return WhisperRuntime(reason=reason)

    devices = _logical_cuda_devices(cuda_count, physical_devices)
    probes = {
        index: first_probe if index == 0 else _probe_cuda_runtime(device_index=index)
        for index in range(cuda_count)
    }
    available_devices = [device for device in devices if probes[device.index].available]
    selected: CudaDeviceInfo | None = None
    if forced and device_index is not None:
        selected = next(
            (item for item in available_devices if item.index == device_index),
            None,
        )
        if selected is None:
            if 0 <= device_index < cuda_count:
                detail = _cuda_unavailable_reason(
                    probes[device_index],
                    nvidia_detected=bool(physical_devices),
                )
                return WhisperRuntime(
                    reason=f"Selected CUDA device {device_index} is unavailable; {detail}"
                )
            return WhisperRuntime(
                reason=f"Selected CUDA device {device_index} is not available; using CPU"
            )
    elif available_devices:
        selected = max(
            available_devices,
            key=lambda item: (
                item.memory_free_mb
                if item.memory_free_mb is not None
                else (
                    item.memory_total_mb
                    if item.memory_total_mb is not None
                    else -1
                )
            ),
        )

    if selected is None:
        errors = [
            probe.error
            for probe in probes.values()
            if probe.error
        ]
        detail = errors[0] if errors else "no compatible CUDA device is available"
        return WhisperRuntime(
            reason=(
                "CTranslate2 CUDA runtime is unavailable: "
                f"{detail}; using CPU. {_cuda_runtime_action()}"
            )
        )

    required_mb = _cuda_memory_required_mb(model_size)
    compute_type = probes[selected.index].compute_type
    available_vram_mb = (
        selected.memory_free_mb
        if selected.memory_free_mb is not None
        else selected.memory_total_mb
    )
    if (
        available_vram_mb is not None
        and available_vram_mb < required_mb
    ):
        supported = probes[selected.index].supported_compute_types
        quantized = next(
            (
                candidate
                for candidate in ("int8_float16", "int8_float32", "int8")
                if candidate in supported
            ),
            None,
        )
        if quantized is not None:
            quantized_required_mb = math.ceil(
                (required_mb - CUDA_MEMORY_RESERVE_MB)
                * CUDA_QUANTIZED_MEMORY_RATIO
                + CUDA_MEMORY_RESERVE_MB
            )
            if not forced and available_vram_mb < quantized_required_mb:
                return WhisperRuntime(
                    reason=(
                        f"CUDA device {selected.index} has only "
                        f"{available_vram_mb} MB available VRAM; even the "
                        f"memory-saving {quantized} path needs about "
                        f"{quantized_required_mb} MB for {model_size}"
                    )
                )
            compute_type = quantized
        elif not forced:
            return WhisperRuntime(
                reason=(
                    f"CUDA device {selected.index} has {available_vram_mb} MB available VRAM, "
                    f"needs about {required_mb} MB for {model_size}"
                )
            )

    if compute_type is None:  # Defensive: available_devices already filters this case.
        return WhisperRuntime(
            reason=_cuda_unavailable_reason(
                probes[selected.index],
                nvidia_detected=bool(physical_devices),
            )
        )

    runtime = WhisperRuntime(
        device="cuda",
        compute_type=compute_type,
        device_index=selected.index,
        label=f"CUDA: {selected.name} · {compute_type}",
        reason=(
            f"selected logical CUDA device {selected.index}"
            if available_vram_mb is None
            else (
                f"selected logical CUDA device {selected.index} "
                f"with {available_vram_mb} MB available VRAM"
                + (
                    "; selected memory-saving compute type because VRAM is "
                    f"below the ~{required_mb} MB conservative estimate"
                    if available_vram_mb < required_mb
                    else ""
                )
            )
        ),
    )
    logger.info("resolved whisper runtime model=%s runtime=%s", model_size, runtime)
    return runtime


def _probe_cuda_runtime(device_index: int = 0) -> CudaRuntimeProbe:
    try:
        import ctranslate2
    except Exception as exc:
        return CudaRuntimeProbe(
            0,
            error=f"CTranslate2 could not be imported: {_exception_summary(exc)}",
        )
    try:
        device_count = max(0, int(ctranslate2.get_cuda_device_count()))
    except Exception as exc:
        return CudaRuntimeProbe(
            0,
            error=f"CTranslate2 could not initialize CUDA: {_exception_summary(exc)}",
        )
    if device_count <= 0:
        mask = os.environ.get("CUDA_VISIBLE_DEVICES")
        mask_hint = ""
        if mask is not None:
            mask_hint = f" CUDA_VISIBLE_DEVICES={mask!r}"
        return CudaRuntimeProbe(
            0,
            error=f"CTranslate2 reports no visible CUDA devices.{mask_hint}",
        )
    if device_index < 0 or device_index >= device_count:
        return CudaRuntimeProbe(
            device_count,
            error=(
                f"logical CUDA device {device_index} is outside the CTranslate2 "
                f"range 0..{device_count - 1}"
            ),
        )
    try:
        supported = set(
            ctranslate2.get_supported_compute_types("cuda", device_index)
        )
    except Exception as exc:
        return CudaRuntimeProbe(
            device_count,
            error=(
                f"CTranslate2 CUDA device {device_index} failed its runtime probe: "
                f"{_exception_summary(exc)}"
            ),
        )
    # Pascal and some older supported NVIDIA architectures do not provide
    # efficient FP16 arithmetic, but CTranslate2 can still execute Whisper
    # with FP32 accumulation. Keep those GPUs usable instead of hiding them.
    for compute_type in (
        "float16",
        "int8_float16",
        "int8",
        "int8_float32",
        "float32",
    ):
        if compute_type in supported:
            return CudaRuntimeProbe(
                device_count,
                compute_type=compute_type,
                supported_compute_types=frozenset(supported),
            )
    supported_label = ", ".join(sorted(supported)) or "none"
    return CudaRuntimeProbe(
        device_count,
        error=(
            f"CTranslate2 CUDA device {device_index} has no supported Whisper "
            f"compute type (reported: {supported_label})"
        ),
    )


def _cuda_device_count() -> int:
    return _probe_cuda_runtime().device_count


def _cuda_compute_type(device_index: int = 0) -> str | None:
    return _probe_cuda_runtime(device_index).compute_type


def _query_cuda_devices() -> list[CudaDeviceInfo]:
    command = [
        "nvidia-smi",
        "--query-gpu=index,uuid,name,memory.total,memory.free",
        "--format=csv,noheader,nounits",
    ]
    try:
        completed = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if completed.returncode != 0:
        return []
    devices: list[CudaDeviceInfo] = []
    for line in completed.stdout.splitlines():
        parts = [part.strip() for part in line.split(",", 4)]
        if len(parts) < 5:
            continue
        try:
            index = int(parts[0])
        except ValueError:
            continue
        try:
            memory_total_mb: int | None = int(parts[3])
        except ValueError:
            memory_total_mb = None
        try:
            memory_free_mb: int | None = int(parts[4])
        except ValueError:
            memory_free_mb = None
        devices.append(
            CudaDeviceInfo(
                index,
                parts[2] or f"CUDA GPU {index}",
                memory_total_mb,
                uuid=parts[1] or None,
                physical_index=index,
                memory_free_mb=memory_free_mb,
            )
        )
    return devices


def _logical_cuda_devices(
    device_count: int,
    physical_devices: Sequence[CudaDeviceInfo],
    environ: Mapping[str, str] | None = None,
) -> list[CudaDeviceInfo]:
    """Map nvidia-smi physical devices to CTranslate2 logical indices."""

    env = os.environ if environ is None else environ
    raw_mask = env.get("CUDA_VISIBLE_DEVICES")
    mask = None if raw_mask is None else [part.strip() for part in raw_mask.split(",")]
    by_uuid = {
        str(device_uuid): device
        for device in physical_devices
        if (device_uuid := getattr(device, "uuid", None))
    }
    # CUDA_VISIBLE_DEVICES numeric ordinals belong to CUDA's enumeration and
    # are not guaranteed to equal NVML/nvidia-smi indices.  Prefer the CUDA
    # driver's UUIDs for every ambiguous inventory, masked or not.  Falling
    # back to generic logical rows is safer than attaching another GPU's VRAM.
    logical_uuids = (
        _query_cuda_logical_uuids(device_count)
        if raw_mask is not None or len(physical_devices) > 1
        else []
    )
    logical_devices: list[CudaDeviceInfo] = []
    for logical_index in range(device_count):
        physical: CudaDeviceInfo | None = None
        if logical_index < len(logical_uuids):
            physical = by_uuid.get(logical_uuids[logical_index])
        elif mask is not None and logical_index < len(mask):
            token = mask[logical_index]
            try:
                int(token)
            except ValueError:
                physical = by_uuid.get(token)
                if physical is None and token:
                    matches = [
                        device
                        for uuid, device in by_uuid.items()
                        if uuid.startswith(token) or token.startswith(uuid)
                    ]
                    if len(matches) == 1:
                        physical = matches[0]
        elif raw_mask is None:
            if len(physical_devices) == 1 and device_count == 1:
                physical = physical_devices[0]
        if physical is None:
            logical_devices.append(
                CudaDeviceInfo(logical_index, f"CUDA GPU {logical_index}", None)
            )
            continue
        physical_index = (
            getattr(physical, "physical_index", None)
            if getattr(physical, "physical_index", None) is not None
            else physical.index
        )
        logical_devices.append(
            CudaDeviceInfo(
                logical_index,
                physical.name,
                physical.memory_total_mb,
                uuid=getattr(physical, "uuid", None),
                physical_index=physical_index,
                memory_free_mb=getattr(physical, "memory_free_mb", None),
            )
        )
    return logical_devices


def _query_cuda_logical_uuids(device_count: int) -> list[str]:
    """Read stable UUIDs in CUDA's own logical device order.

    NVML/``nvidia-smi`` indices are not guaranteed to use CUDA's enumeration
    order. Matching UUIDs prevents Auto from attaching one card's VRAM/name to
    another logical ordinal on heterogeneous multi-GPU systems.
    """

    if device_count <= 0:
        return []
    return _query_cuda_driver_inventory()[:device_count]


def _query_cuda_driver_inventory() -> list[str]:
    """Return visible CUDA-device UUIDs without depending on nvidia-smi."""

    import ctypes

    try:
        if sys.platform.startswith("win"):
            driver = ctypes.WinDLL("nvcuda.dll")
        elif sys.platform.startswith("linux"):
            driver = ctypes.CDLL("libcuda.so.1")
        else:
            return []
        if int(driver.cuInit(0)) != 0:
            return []
        count = ctypes.c_int()
        if int(driver.cuDeviceGetCount(ctypes.byref(count))) != 0 or count.value <= 0:
            return []
        device_get = driver.cuDeviceGet
        uuid_get = getattr(driver, "cuDeviceGetUuid_v2", None) or getattr(
            driver,
            "cuDeviceGetUuid",
            None,
        )
        if uuid_get is None:
            return []

        class CuUuid(ctypes.Structure):
            _fields_ = [("bytes", ctypes.c_ubyte * 16)]

        values: list[str] = []
        for logical_index in range(count.value):
            device = ctypes.c_int()
            if int(device_get(ctypes.byref(device), logical_index)) != 0:
                return []
            value = CuUuid()
            if int(uuid_get(ctypes.byref(value), device)) != 0:
                return []
            raw = bytes(value.bytes).hex()
            values.append(
                "GPU-"
                + "-".join((raw[:8], raw[8:12], raw[12:16], raw[16:20], raw[20:]))
            )
        return values
    except (AttributeError, OSError, TypeError, ValueError):
        return []


def _cuda_device_mapping_reason(device: CudaDeviceInfo) -> str | None:
    physical_index = getattr(device, "physical_index", None)
    if physical_index is None or physical_index == device.index:
        return None
    return (
        f"logical device {device.index} maps to physical NVIDIA GPU "
        f"{physical_index} by stable CUDA UUID"
    )


def _cuda_runtime_action() -> str:
    return (
        "Check NVIDIA driver compatibility, CUDA_VISIBLE_DEVICES, and the matching "
        "CUDA/cuBLAS/cuDNN runtime required by this CTranslate2 build"
    )


def _cuda_unavailable_reason(
    probe: CudaRuntimeProbe,
    *,
    nvidia_detected: bool,
) -> str:
    prefix = (
        "NVIDIA GPU was detected, but the CTranslate2 CUDA runtime is unavailable"
        if nvidia_detected
        else "CTranslate2 CUDA runtime is unavailable"
    )
    detail = (
        probe.error or "the runtime probe did not return a compatible compute type"
    ).rstrip(" .;")
    return f"{prefix}: {detail}. {_cuda_runtime_action()}."


def _exception_summary(exc: BaseException) -> str:
    detail = " ".join(str(exc).split())
    if not detail:
        return type(exc).__name__
    return f"{type(exc).__name__}: {detail}"


def _unsupported_gpu_summary() -> str | None:
    return "; ".join(_unsupported_gpu_lines()[:3]) or None


def _unsupported_gpu_lines() -> list[str]:
    try:
        completed = subprocess.run(
            ["lspci"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if completed.returncode != 0:
        return []
    lines = []
    for line in completed.stdout.splitlines():
        lower = line.lower()
        if not any(token in lower for token in ("vga", "3d", "display")):
            continue
        if "nvidia" in lower:
            continue
        if any(token in lower for token in ("amd", "radeon", "intel")):
            lines.append(line.strip())
    return lines


def _cuda_memory_required_mb(model_size: str | None) -> int:
    model = (model_size or DEFAULT_MODEL_SIZE).strip().lower()
    if model not in MODEL_CHOICES:
        model = "large"
    return CUDA_MODEL_MEMORY_MB[model] + CUDA_MEMORY_RESERVE_MB


def normalize_proxy_environment(
    environ: dict[str, str] | None = None,
) -> dict[str, tuple[str, str]]:
    env = environ if environ is not None else os.environ
    changes: dict[str, tuple[str, str]] = {}
    for name in PROXY_ENV_NAMES:
        value = env.get(name)
        if not value:
            continue
        stripped = value.strip()
        if stripped.lower().startswith("socks://"):
            normalized = f"socks5://{stripped.split('://', 1)[1]}"
            env[name] = normalized
            changes[name] = (value, normalized)
    return changes


def huggingface_token(environ: dict[str, str] | None = None) -> str | None:
    env = environ if environ is not None else os.environ
    for name in ("HF_TOKEN", "HUGGINGFACE_HUB_TOKEN"):
        value = (env.get(name) or "").strip()
        if value:
            return value
    return None


def huggingface_endpoint(environ: dict[str, str] | None = None) -> str:
    env = environ if environ is not None else os.environ
    endpoint = (
        env.get("HF_ENDPOINT")
        or env.get("PRETTY_LISTENER_HF_ENDPOINT")
        or "https://huggingface.co"
    )
    return endpoint.strip().rstrip("/") or "https://huggingface.co"


def huggingface_download_mode(environ: dict[str, str] | None = None) -> str:
    env = environ if environ is not None else os.environ
    value = (env.get("PRETTY_LISTENER_HF_DOWNLOAD_MODE") or "auto").strip().lower()
    return value if value in {"auto", "direct"} else "auto"


def _prepare_network_environment() -> None:
    logger = get_logger()
    endpoint = (os.environ.get("PRETTY_LISTENER_HF_ENDPOINT") or "").strip()
    if endpoint and not os.environ.get("HF_ENDPOINT"):
        os.environ["HF_ENDPOINT"] = endpoint.rstrip("/")
        logger.info("using HuggingFace endpoint override: %s", os.environ["HF_ENDPOINT"])
    changes = normalize_proxy_environment()
    if not changes:
        return
    for name, (old, new) in changes.items():
        logger.info(
            "normalized proxy environment %s from %s to %s",
            name,
            _redact_proxy_url(old),
            _redact_proxy_url(new),
        )


def _redact_proxy_url(value: str) -> str:
    if "@" not in value:
        return value
    scheme, rest = value.split("://", 1) if "://" in value else ("", value)
    host_part = rest.rsplit("@", 1)[-1]
    return f"{scheme}://***@{host_part}" if scheme else f"***@{host_part}"


def _load_model(
    model_size: str,
    device: str,
    compute_type: str,
    device_index: int = 0,
    model_path: str | None = None,
):
    if _is_parakeet_model(model_size):
        raise RuntimeError(
            "Parakeet uses the NeMo-Speech offline backend and must not be "
            "loaded through faster-whisper."
        )
    _prepare_network_environment()
    global _MODEL, _MODEL_KEY
    requested_key = (model_size, device, compute_type, device_index)
    key = requested_key
    if _MODEL is None or _MODEL_KEY != key:
        from .faster_whisper_compat import (
            BundledFfmpegWhisperModel,
            install_frozen_av_stub,
        )

        install_frozen_av_stub()
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise RuntimeError(
                "Missing dependency 'faster-whisper'. Install the project dependencies first."
            ) from exc
        try:
            delegate = WhisperModel(
                model_path or key[0],
                device=key[1],
                compute_type=key[2],
                device_index=key[3],
            )
            _MODEL = BundledFfmpegWhisperModel(delegate)
            _MODEL_KEY = key
        except Exception as exc:
            if key[1] == "cpu":
                raise
            logger = get_logger()
            logger.exception(
                "failed to load whisper runtime model=%s device=%s compute_type=%s device_index=%s",
                model_size,
                device,
                compute_type,
                device_index,
            )
            raise RuntimeError(
                f"Could not load faster-whisper on CUDA device {device_index} "
                f"({compute_type}): {_exception_summary(exc)}. "
                f"{_cuda_runtime_action()}; then restart Pretty Listener, "
                "or select CPU in settings."
            ) from exc
    return _MODEL


def preload_model_job(
    model_size: str,
    device: str,
    compute_type: str,
    device_index: int = 0,
    event_queue: Any | None = None,
    route_policy: str = "auto",
    download_profile: str = "maximum",
    model_path: str | None = None,
) -> WhisperRuntime:
    if _is_parakeet_model(model_size):
        return _preload_parakeet_job(event_queue, model_path=model_path)
    resolved_model_path = model_path or (
        _download_model_with_progress(
            model_size,
            event_queue,
            route_policy=route_policy,
            download_profile=download_profile,
        )
        if event_queue is not None
        else None
    )
    _emit_model_load_progress(
        event_queue,
        model_size,
        "loading",
        None,
        None,
        "Загрузка модели в память",
    )
    if resolved_model_path is None:
        _load_model(model_size, device, compute_type, device_index)
    else:
        _load_model(
            model_size,
            device,
            compute_type,
            device_index,
            model_path=resolved_model_path,
        )
    key = _MODEL_KEY or (model_size, device, compute_type, device_index)
    loaded_device = key[1]
    loaded_compute_type = key[2]
    loaded_device_index = key[3]
    if loaded_device == "cuda":
        label = f"CUDA device {loaded_device_index} · {loaded_compute_type}"
        reason = "model preloaded on CUDA"
    else:
        label = f"{loaded_device.upper()} · {loaded_compute_type}"
        reason = "model preloaded on CPU"
        if device != loaded_device:
            reason = f"fallback from {device} to CPU during model preload"
    return WhisperRuntime(
        device=loaded_device,
        compute_type=loaded_compute_type,
        device_index=loaded_device_index,
        label=label,
        reason=reason,
    )


def _resolve_parakeet_job_runtime(model_path: str | None = None):  # type: ignore[no-untyped-def]
    from .parakeet_install import resolve_parakeet_runtime

    runtime = resolve_parakeet_runtime()
    if model_path is not None and os.path.normcase(
        os.path.abspath(model_path)
    ) != os.path.normcase(os.path.abspath(runtime.model_path)):
        raise RuntimeError(
            "The selected Parakeet model path does not match the verified "
            "pinned NeMo-Speech installation."
        )
    return runtime


def _preload_parakeet_job(
    event_queue: Any | None,
    *,
    model_path: str | None = None,
) -> WhisperRuntime:
    """Install/verify the offline runtime; CLI jobs load it per invocation."""

    _emit_model_load_progress(
        event_queue,
        "parakeet",
        "checking",
        None,
        None,
        "Проверка NeMo-Speech и Parakeet TDT v3 Q8",
    )
    try:
        runtime = _resolve_parakeet_job_runtime(model_path)
    except Exception as initial_error:
        from .parakeet_install import (
            ParakeetRuntimeUnavailable,
            install_parakeet_runtime,
        )

        if not isinstance(initial_error, ParakeetRuntimeUnavailable):
            raise
        if model_path is not None:
            raise RuntimeError(
                "An unverified Parakeet model_path cannot replace the pinned "
                "atomic installation."
            ) from initial_error

        def report(event: ModelDownloadProgress) -> None:
            _emit_model_load_progress(
                event_queue,
                "parakeet",
                event.stage,
                event.downloaded_bytes,
                event.total_bytes,
                event.detail,
                speed_bps=event.speed_bps,
                eta_seconds=event.eta_seconds,
                route=event.route,
                engine=event.engine,
                retry_count=event.retry_count,
                resumed_bytes=event.resumed_bytes,
            )

        runtime = install_parakeet_runtime(progress=report)
    descriptor = parakeet_runtime_descriptor()
    _emit_model_load_progress(
        event_queue,
        "parakeet",
        "done",
        None,
        None,
        (
            f"NeMo-Speech {runtime.runtime_version}; "
            f"модель {runtime.model_revision[:12]} готова"
        ),
    )
    return replace(
        descriptor,
        reason=(
            f"verified NeMo-Speech {runtime.runtime_version}; "
            "model loads once per offline job"
        ),
    )


def _download_model_with_progress(
    model_size: str,
    event_queue: Any | None,
    route_policy: str = "auto",
    download_profile: str = "maximum",
) -> str | None:
    _prepare_network_environment()
    try:
        from faster_whisper import utils as whisper_utils
    except ImportError:
        return None

    repo_id = _model_repo_id(model_size, whisper_utils)
    token = huggingface_token()
    _emit_model_load_progress(
        event_queue,
        model_size,
        "checking",
        None,
        None,
        f"Проверка кэша HuggingFace: {repo_id}"
        + (" · авторизовано" if token else " · без токена"),
    )
    request_value = whisper_model_download_request(
        model_size,
        route_policy=route_policy,
        download_profile=download_profile,
        repo_id=repo_id,
        token=token,
    )

    def report(event: ModelDownloadProgress) -> None:
        _emit_model_load_progress(
            event_queue,
            model_size,
            event.stage,
            event.downloaded_bytes,
            event.total_bytes,
            event.detail,
            speed_bps=event.speed_bps,
            eta_seconds=event.eta_seconds,
            route=event.route,
            engine=event.engine,
            retry_count=event.retry_count,
            resumed_bytes=event.resumed_bytes,
        )

    return download_model_request(request_value, report).path


def whisper_model_download_request(
    model_size: str,
    route_policy: str = "auto",
    download_profile: str = "maximum",
    job_id: str | None = None,
    *,
    repo_id: str | None = None,
    token: str | None = None,
) -> ModelDownloadRequest:
    if repo_id is None:
        try:
            from faster_whisper import utils as whisper_utils
        except ImportError as exc:
            raise RuntimeError("Для загрузки Whisper нужен faster-whisper.") from exc
        repo_id = _model_repo_id(model_size, whisper_utils)
    if token is None:
        token = huggingface_token()
    route = "direct" if huggingface_download_mode() == "direct" else route_policy
    return ModelDownloadRequest(
        job_id=job_id or f"stt-{model_size}-{int(time.time())}",
        model_kind=f"stt:{model_size}",
        repo_id=repo_id,
        destination=str(data_dir() / "models" / "stt" / _repo_slug(repo_id)),
        allow_patterns=tuple(WHISPER_MODEL_ALLOW_PATTERNS),
        required_files=("config.json", "model.bin", "tokenizer.json"),
        probe_filename="config.json",
        route_policy=route,
        profile=download_profile,
        token=token,
        endpoint=huggingface_endpoint(),
    )


def _model_repo_id(model_size: str, whisper_utils: Any) -> str:
    if "/" in model_size:
        return model_size
    models = getattr(whisper_utils, "_MODELS", {})
    repo_id = models.get(model_size)
    if repo_id is None:
        raise ValueError(f"Invalid model size '{model_size}'")
    return str(repo_id)


def whisper_model_cached_path(model_size: str) -> str | None:
    try:
        import huggingface_hub
        from faster_whisper import utils as whisper_utils
        from faster_whisper.utils import disabled_tqdm
    except ImportError:
        return None

    try:
        repo_id = _model_repo_id(model_size, whisper_utils)
    except Exception:
        return None

    token = huggingface_token()
    try:
        kwargs: dict[str, Any] = {
            "repo_id": repo_id,
            "local_files_only": True,
            "allow_patterns": WHISPER_MODEL_ALLOW_PATTERNS,
            "tqdm_class": disabled_tqdm,
        }
        if token:
            kwargs["token"] = token
        cached_path = Path(huggingface_hub.snapshot_download(**kwargs))
        if _whisper_model_path_has_required_files(cached_path):
            return str(cached_path)
    except Exception:
        pass

    direct_path = data_dir() / "models" / "stt" / _repo_slug(repo_id)
    return str(direct_path) if _whisper_model_path_has_required_files(direct_path) else None


def whisper_model_is_cached(model_size: str) -> bool:
    return whisper_model_cached_path(model_size) is not None


def _whisper_model_path_has_required_files(path: Path) -> bool:
    if not path.exists():
        return False
    found = {item.name for item in path.rglob("*") if item.is_file()}
    return {"config.json", "model.bin", "tokenizer.json"}.issubset(found)


def _huggingface_resolve_url(repo_id: str, filename: str) -> str:
    endpoint = huggingface_endpoint()
    safe_repo = parse.quote(repo_id.strip("/"), safe="/")
    safe_filename = parse.quote(filename.strip("/"), safe="/")
    return f"{endpoint}/{safe_repo}/resolve/main/{safe_filename}"


def _repo_slug(repo_id: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in repo_id).strip("_")


def _emit_model_load_progress(
    event_queue: Any | None,
    model_size: str,
    stage: str,
    downloaded_bytes: int | None,
    total_bytes: int | None,
    detail: str | None,
    *,
    speed_bps: float | None = None,
    eta_seconds: float | None = None,
    route: str | None = None,
    engine: str | None = None,
    retry_count: int = 0,
    resumed_bytes: int = 0,
) -> None:
    if event_queue is None:
        return
    try:
        event_queue.put(
            ModelLoadProgress(
                model_size=model_size,
                stage=stage,
                downloaded_bytes=downloaded_bytes,
                total_bytes=total_bytes,
                detail=detail,
                updated_at=time.time(),
                speed_bps=speed_bps,
                eta_seconds=eta_seconds,
                route=route,
                engine=engine,
                retry_count=retry_count,
                resumed_bytes=resumed_bytes,
            )
        )
    except Exception:
        pass


def _write_temp_wav(batch: AudioBatch | SpeakerTurn) -> Path:
    temp = tempfile.NamedTemporaryFile(
        prefix="pretty-listener-", suffix=".wav", delete=False
    )
    path = Path(temp.name)
    temp.close()
    try:
        pcm_bytes = batch.pcm_bytes
        if (
            isinstance(batch, SpeakerTurn)
            and batch.audio_path is not None
            and batch.audio_start_seconds is not None
            and batch.audio_end_seconds is not None
        ):
            with wave.open(batch.audio_path, "rb") as source:
                if (
                    source.getnchannels() != 1
                    or source.getsampwidth() != SAMPLE_WIDTH_BYTES
                    or source.getframerate() != batch.sample_rate
                ):
                    raise RuntimeError("Referenced audio has an unexpected WAV format.")
                start_frame = max(
                    0,
                    min(
                        source.getnframes(),
                        round(batch.audio_start_seconds * batch.sample_rate),
                    ),
                )
                end_frame = max(
                    start_frame,
                    min(
                        source.getnframes(),
                        round(batch.audio_end_seconds * batch.sample_rate),
                    ),
                )
                source.setpos(start_frame)
                pcm_bytes = source.readframes(end_frame - start_frame)
        with wave.open(str(path), "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(SAMPLE_WIDTH_BYTES)
            wav_file.setframerate(batch.sample_rate)
            wav_file.writeframes(pcm_bytes)
        return path
    except Exception:
        path.unlink(missing_ok=True)
        raise


def _transcribe_parakeet_turns(
    turns: Sequence[SpeakerTurn],
    *,
    model_path: str | None = None,
    cancellation_check: Callable[[], bool] | None = None,
    runtime: Any | None = None,
) -> list[TranscriptionResult]:
    """Transcribe pre-cut turns with one NeMo-Speech directory invocation."""

    if not turns:
        return []
    from .parakeet_transcription import (
        ParakeetBatchInput,
        decode_parakeet_timed_media_batch,
    )

    runtime = runtime or _resolve_parakeet_job_runtime(model_path)
    wav_paths: list[Path] = []
    try:
        inputs: list[ParakeetBatchInput] = []
        for index, turn in enumerate(turns):
            wav_path = _write_temp_wav(turn)
            wav_paths.append(wav_path)
            inputs.append(
                ParakeetBatchInput(
                    key=str(index),
                    audio_path=str(wav_path),
                    duration_seconds=max(0.0, turn.ended_at - turn.started_at),
                )
            )
        transcripts = decode_parakeet_timed_media_batch(
            inputs,
            runtime=runtime,
            cancellation_check=cancellation_check,
        )
        if len(transcripts) != len(turns):
            raise RuntimeError(
                "Parakeet batch did not return one atomic result per turn."
            )
        return [
            _parakeet_turn_result(turn, transcripts[str(index)])
            for index, turn in enumerate(turns)
        ]
    finally:
        for wav_path in wav_paths:
            wav_path.unlink(missing_ok=True)


def _parakeet_turn_result(
    turn: SpeakerTurn,
    transcript: TimedWordTranscript,
) -> TranscriptionResult:
    words = tuple(transcript.words)
    text = "".join(word.text for word in words).strip()
    turn_duration = max(0.0, turn.ended_at - turn.started_at)
    first_offset = words[0].started_at if words else 0.0
    last_offset = words[-1].ended_at if words else turn_duration
    result_started_at = turn.started_at + min(
        turn_duration,
        max(0.0, first_offset),
    )
    result_ended_at = turn.started_at + min(
        turn_duration,
        max(first_offset, last_offset),
    )
    return TranscriptionResult(
        source=turn.source,
        device_name=turn.device_name,
        started_at=result_started_at,
        ended_at=max(result_started_at, result_ended_at),
        recognized_at=transcript.recognized_at,
        language=transcript.language,
        language_probability=transcript.language_probability,
        text=text,
        speaker_voiceprint=turn.speaker_voiceprint,
        clustering_voiceprint=turn.clustering_voiceprint,
        local_cluster_id=turn.local_cluster_id,
        voiceprint_quality=_voiceprint_quality_for_turn(turn),
    )


def transcribe_batch(
    batch: AudioBatch,
    model_size: str = DEFAULT_MODEL_SIZE,
    device: str = DEFAULT_DEVICE,
    compute_type: str = DEFAULT_COMPUTE_TYPE,
    device_index: int = 0,
    job_id: str | None = None,
    dialog_id: int | None = None,
    event_queue: Any | None = None,
    model_path: str | None = None,
    cancellation_event: Any | None = None,
) -> TranscriptionResult | list[TranscriptionResult]:
    logger = get_logger()
    kind: ProcessingKind = "live_batch"
    label = _batch_label(batch)
    logger.info("transcribe_batch started job_id=%s label=%s", job_id, label)
    if batch.source == "remote":
        _emit_processing_progress(
            event_queue,
            job_id,
            kind,
            "speech_scan",
            0,
            1,
            0,
            label,
            None,
        )

        def progress_callback(
            stage: str, completed: int, total: int | None, detail: str | None
        ) -> None:
            percent = _analysis_percent(stage, completed, total, has_extract=False)
            _emit_processing_progress(
                event_queue,
                job_id,
                kind,
                stage,
                completed,
                total,
                percent,
                label,
                detail,
            )

        turns = SpeakerTurnAnalyzer().analyze(
            pcm_bytes=batch.pcm_bytes,
            sample_rate=batch.sample_rate,
            source=batch.source,
            started_at=batch.started_at,
            device_name=batch.device_name,
            progress_callback=progress_callback,
        )
        turns = SpeakerTurnCoalescer().coalesce(turns)
        if not turns:
            turns = [
                SpeakerTurn(
                    source="remote",
                    device_name=batch.device_name,
                    started_at=batch.started_at,
                    ended_at=batch.ended_at,
                    sample_rate=batch.sample_rate,
                    pcm_bytes=batch.pcm_bytes,
                    speaker_voiceprint=batch.speaker_voiceprint
                    or extract_voiceprint(
                        batch.pcm_bytes,
                        batch.sample_rate,
                        SAMPLE_WIDTH_BYTES,
                    ),
                    local_cluster_id=batch.local_cluster_id,
                )
            ]
        _emit_assignment_plan(event_queue, job_id, dialog_id, kind, turns)
        return _transcribe_turns(
            turns,
            model=None,
            model_size=model_size,
            device=device,
            compute_type=compute_type,
            device_index=device_index,
            event_queue=event_queue,
            job_id=job_id,
            dialog_id=dialog_id,
            kind=kind,
            label=label,
            file_index=None,
            model_path=model_path,
            cancellation_event=cancellation_event,
        )

    speaker_voiceprint = (
        batch.speaker_voiceprint
        if batch.speaker_voiceprint is not None
        else None
    )
    turn = SpeakerTurn(
        source=batch.source,
        device_name=batch.device_name,
        started_at=batch.started_at,
        ended_at=batch.ended_at,
        sample_rate=batch.sample_rate,
        pcm_bytes=batch.pcm_bytes,
        speaker_voiceprint=speaker_voiceprint,
        local_cluster_id=batch.local_cluster_id,
    )
    results = _transcribe_turns(
        [turn],
        model=None,
        model_size=model_size,
        device=device,
        compute_type=compute_type,
        device_index=device_index,
        event_queue=event_queue,
        job_id=job_id,
        dialog_id=dialog_id,
        kind=kind,
        label=label,
        file_index=None,
        model_path=model_path,
        cancellation_event=cancellation_event,
    )
    return results[0] if results else TranscriptionResult(
        source=batch.source,
        device_name=batch.device_name,
        started_at=batch.started_at,
        ended_at=batch.ended_at,
        recognized_at=time.time(),
        language=None,
        language_probability=None,
        text="",
        speaker_voiceprint=speaker_voiceprint,
        local_cluster_id=batch.local_cluster_id,
        voiceprint_quality={
            "duration_ms": batch.duration_ms,
            "local_cluster_id": batch.local_cluster_id,
            "has_voiceprint": speaker_voiceprint is not None,
        },
    )


def analyze_batch_job(
    batch: AudioBatch,
    job_id: str,
    dialog_id: int,
    event_queue: Any | None = None,
) -> list[SpeakerTurn]:
    logger = get_logger()
    kind: ProcessingKind = "live_batch"
    label = _batch_label(batch)
    logger.info("analyze_batch started job_id=%s label=%s", job_id, label)
    if batch.source != "remote":
        return [
            SpeakerTurn(
                source=batch.source,
                device_name=batch.device_name,
                started_at=batch.started_at,
                ended_at=batch.ended_at,
                sample_rate=batch.sample_rate,
                pcm_bytes=batch.pcm_bytes,
                speaker_voiceprint=batch.speaker_voiceprint,
                local_cluster_id=batch.local_cluster_id,
                speech_duration=max(0.0, batch.ended_at - batch.started_at),
            )
        ]

    _emit_processing_progress(
        event_queue,
        job_id,
        kind,
        "speech_scan",
        0,
        1,
        0,
        label,
        None,
    )

    def progress_callback(
        stage: str, completed: int, total: int | None, detail: str | None
    ) -> None:
        percent = _analysis_percent(stage, completed, total, has_extract=False)
        _emit_processing_progress(
            event_queue,
            job_id,
            kind,
            stage,
            completed,
            total,
            percent,
            label,
            detail,
        )

    turns = SpeakerTurnAnalyzer().analyze(
        pcm_bytes=batch.pcm_bytes,
        sample_rate=batch.sample_rate,
        source=batch.source,
        started_at=batch.started_at,
        device_name=batch.device_name,
        progress_callback=progress_callback,
    )
    if not turns:
        turns = [
            SpeakerTurn(
                source="remote",
                device_name=batch.device_name,
                started_at=batch.started_at,
                ended_at=batch.ended_at,
                sample_rate=batch.sample_rate,
                pcm_bytes=batch.pcm_bytes,
                speaker_voiceprint=batch.speaker_voiceprint
                or extract_voiceprint(
                    batch.pcm_bytes,
                    batch.sample_rate,
                    SAMPLE_WIDTH_BYTES,
                ),
                local_cluster_id=batch.local_cluster_id,
                speech_duration=max(0.0, batch.ended_at - batch.started_at),
            )
        ]
    _emit_assignment_plan(event_queue, job_id, dialog_id, kind, turns)
    return turns


def _transcribe_turns(
    turns: list[SpeakerTurn],
    model=None,  # type: ignore[no-untyped-def]
    model_size: str = DEFAULT_MODEL_SIZE,
    device: str = DEFAULT_DEVICE,
    compute_type: str = DEFAULT_COMPUTE_TYPE,
    device_index: int = 0,
    event_queue: Any | None = None,
    job_id: str | None = None,
    dialog_id: int | None = None,
    kind: ProcessingKind = "live_batch",
    label: str = "",
    file_index: int | None = None,
    model_path: str | None = None,
    cancellation_event: Any | None = None,
) -> list[TranscriptionResult]:
    results: list[TranscriptionResult] = []
    total_turns = len(turns)
    _emit_processing_progress(
        event_queue,
        job_id,
        kind,
        "transcribing",
        0,
        total_turns,
        45 if total_turns else 100,
        label,
        "0 turns" if not total_turns else f"0/{total_turns}",
    )
    if _is_parakeet_model(model_size):
        def parakeet_cancelled() -> bool:
            if cancellation_event is None:
                return False
            try:
                return bool(cancellation_event.is_set())
            except Exception:
                return False

        indexed_results = [
            (index, result)
            for index, result in enumerate(
                _transcribe_parakeet_turns(
                    turns,
                    model_path=model_path,
                    cancellation_check=parakeet_cancelled,
                ),
                start=1,
            )
        ]
    elif len(turns) > 1:
        indexed_results = _parallel_transcribe_turns(
            turns,
            model_size=model_size,
            device=device,
            compute_type=compute_type,
            device_index=device_index,
            model_path=model_path,
        )
    else:
        local_model = model or _load_model(
            model_size,
            device,
            compute_type,
            device_index,
            model_path=model_path,
        )
        indexed_results = [
            (index, _transcribe_turn(turn, local_model))
            for index, turn in enumerate(turns, start=1)
        ]

    for index, result in indexed_results:
        results.append(result)
        if dialog_id is not None:
            _put_event(
                event_queue,
                TranscribedTurnResult(
                    job_id=job_id or "",
                    dialog_id=dialog_id,
                    result=result,
                    file_index=file_index,
                    turn_index=index,
                    total_turns=total_turns,
                ),
            )
        percent = 45 + round((index / max(1, total_turns)) * 50)
        _emit_processing_progress(
            event_queue,
            job_id,
            kind,
            "transcribing",
            index,
            total_turns,
            min(95, percent),
            label,
            f"{index}/{total_turns}",
        )
    _emit_processing_progress(
        event_queue,
        job_id,
        kind,
        "done",
        total_turns,
        total_turns,
        100,
        label,
        None,
    )
    return results


def _parallel_transcribe_turns(
    turns: list[SpeakerTurn],
    model_size: str,
    device: str,
    compute_type: str,
    device_index: int = 0,
    model_path: str | None = None,
) -> list[tuple[int, TranscriptionResult]]:
    runtime = WhisperRuntime(
        device=device,
        compute_type=compute_type,
        device_index=device_index,
    )
    max_workers = min(transcription_worker_count(model_size, runtime), len(turns))
    if max_workers <= 1:
        model = _load_model(
            model_size,
            device,
            compute_type,
            device_index,
            model_path=model_path,
        )
        return [
            (index, _transcribe_turn(turn, model))
            for index, turn in enumerate(turns, start=1)
        ]

    context = multiprocessing.get_context("spawn")
    with concurrent.futures.ProcessPoolExecutor(
        max_workers=max_workers,
        mp_context=context,
    ) as executor:
        futures = {
            executor.submit(
                _transcribe_turn_worker,
                turn,
                model_size,
                device,
                compute_type,
                device_index,
                model_path,
            ): index
            for index, turn in enumerate(turns, start=1)
        }
        completed: dict[int, TranscriptionResult] = {}
        for future in concurrent.futures.as_completed(futures):
            completed[futures[future]] = future.result()
    return [(index, completed[index]) for index in sorted(completed)]


def _transcribe_turn_worker(
    turn: SpeakerTurn,
    model_size: str,
    device: str,
    compute_type: str,
    device_index: int = 0,
    model_path: str | None = None,
) -> TranscriptionResult:
    if _is_parakeet_model(model_size):
        return _transcribe_parakeet_turns(
            (turn,),
            model_path=model_path,
        )[0]
    model = _load_model(
        model_size,
        device,
        compute_type,
        device_index,
        model_path=model_path,
    )
    return _transcribe_turn(turn, model)


def transcribe_turn_job(
    turn: SpeakerTurn,
    model_size: str,
    device: str,
    compute_type: str,
    device_index: int,
    job_id: str,
    dialog_id: int,
    kind: ProcessingKind,
    label: str,
    file_index: int | None,
    turn_index: int,
    total_turns: int,
    event_queue: Any | None = None,
    model_path: str | None = None,
    cancellation_event: Any | None = None,
) -> TranscriptionResult:
    logger = get_logger()
    started_count = max(0, turn_index - 1)
    start_percent = 45 + round((started_count / max(1, total_turns)) * 50)
    _emit_processing_progress(
        event_queue,
        job_id,
        kind,
        "transcribing",
        started_count,
        total_turns,
        min(95, start_percent),
        label,
        f"{turn_index}/{total_turns}",
    )
    logger.info(
        "transcribe_turn started job_id=%s turn=%s/%s label=%s",
        job_id,
        turn_index,
        total_turns,
        label,
    )
    try:
        if _is_parakeet_model(model_size):
            result = _transcribe_parakeet_turns(
                (turn,),
                model_path=model_path,
                cancellation_check=(
                    None
                    if cancellation_event is None
                    else cancellation_event.is_set
                ),
            )[0]
        else:
            result = _transcribe_turn_worker(
                turn,
                model_size,
                device,
                compute_type,
                device_index,
                model_path,
            )
    except Exception:
        logger.exception(
            "transcribe_turn failed job_id=%s turn=%s/%s label=%s",
            job_id,
            turn_index,
            total_turns,
            label,
        )
        raise
    _put_event(
        event_queue,
        TranscribedTurnResult(
            job_id=job_id,
            dialog_id=dialog_id,
            result=result,
            file_index=file_index,
            turn_index=turn_index,
            total_turns=total_turns,
        ),
    )
    end_percent = 45 + round((turn_index / max(1, total_turns)) * 50)
    _emit_processing_progress(
        event_queue,
        job_id,
        kind,
        "transcribing",
        turn_index,
        total_turns,
        min(95, end_percent),
        label,
        f"{turn_index}/{total_turns}",
    )
    return result


def transcribe_turns_job(
    turns: list[SpeakerTurn],
    model_size: str,
    device: str,
    compute_type: str,
    device_index: int,
    job_id: str,
    dialog_id: int,
    kind: ProcessingKind,
    label: str,
    file_index: int | None = None,
    event_queue: Any | None = None,
    model_path: str | None = None,
    cancellation_event: Any | None = None,
) -> list[TranscriptionResult]:
    """Process-safe ordered multi-turn job with streamed result events."""

    return _transcribe_turns(
        turns,
        model_size=model_size,
        device=device,
        compute_type=compute_type,
        device_index=device_index,
        event_queue=event_queue,
        job_id=job_id,
        dialog_id=dialog_id,
        kind=kind,
        label=label,
        file_index=file_index,
        model_path=model_path,
        cancellation_event=cancellation_event,
    )


@dataclass(frozen=True)
class _AttributedTextPiece:
    started_at: float
    ended_at: float
    text: str
    turn_index: int | None


@dataclass(frozen=True)
class _AttributedMediaContext:
    turns: list[SpeakerTurn]
    audio_path: str
    duration_seconds: float
    timeline_origin: float


@dataclass(frozen=True)
class _OwnedWindowWord:
    token: TimedWordToken
    window_index: int
    word_index: int
    core_start: float
    core_end: float


class _WordTimestampsUnavailable(RuntimeError):
    """Raised when a model cannot provide safe word-level attribution."""


def _transcribe_with_optional_kwargs(
    model,  # type: ignore[no-untyped-def]
    audio_path: str,
    kwargs: dict[str, object],
    optional_names: tuple[str, ...],
):  # type: ignore[no-untyped-def]
    """Retry older/mock Whisper APIs after removing only rejected options."""
    compatible_kwargs = dict(kwargs)
    while True:
        try:
            return model.transcribe(audio_path, **compatible_kwargs)
        except TypeError as exc:
            message = str(exc)
            rejected = next(
                (
                    name
                    for name in optional_names
                    if name in compatible_kwargs and name in message
                ),
                None,
            )
            if rejected is None:
                raise
            compatible_kwargs.pop(rejected)


def _artifact_string(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Timed-word transcript {field} must be a non-empty string.")
    return value


def _finite_artifact_number(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Timed-word transcript {field} must be numeric.")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"Timed-word transcript {field} must be finite.")
    return result


def _validate_timed_word_transcript(transcript: TimedWordTranscript) -> None:
    if isinstance(transcript.schema_version, bool) or transcript.schema_version != 1:
        raise ValueError(
            f"Unsupported timed-word transcript schema: {transcript.schema_version!r}."
        )
    _artifact_string(transcript.audio_path, "audio_path")
    duration = _finite_artifact_number(
        transcript.duration_seconds, "duration_seconds"
    )
    if duration < 0.0:
        raise ValueError("Timed-word transcript duration cannot be negative.")
    recognized_at = _finite_artifact_number(
        transcript.recognized_at, "recognized_at"
    )
    if recognized_at < 0.0:
        raise ValueError("Timed-word transcript recognized_at cannot be negative.")
    if transcript.language is not None and not isinstance(transcript.language, str):
        raise ValueError("Timed-word transcript language must be a string or null.")
    if transcript.language_probability is not None:
        probability = _finite_artifact_number(
            transcript.language_probability, "language_probability"
        )
        if not 0.0 <= probability <= 1.0:
            raise ValueError(
                "Timed-word transcript language_probability must be between 0 and 1."
            )
    for index, word in enumerate(transcript.words):
        if not isinstance(word, TimedWordToken):
            raise ValueError(f"Timed-word transcript word {index} has an invalid type.")
        started_at = _finite_artifact_number(
            word.started_at, f"word[{index}].started_at"
        )
        ended_at = _finite_artifact_number(
            word.ended_at, f"word[{index}].ended_at"
        )
        if started_at < 0.0 or ended_at < started_at or ended_at > duration:
            raise ValueError(f"Timed-word transcript word {index} has invalid bounds.")
        if not isinstance(word.text, str) or not word.text.strip():
            raise ValueError(f"Timed-word transcript word {index} has empty text.")


def _attributed_media_context(
    turns: Sequence[SpeakerTurn],
    duration_seconds: float | None,
) -> _AttributedMediaContext:
    referenced = [
        turn
        for turn in turns
        if turn.audio_path is not None
        and turn.audio_start_seconds is not None
        and turn.audio_end_seconds is not None
    ]
    if len(referenced) != len(turns):
        raise ValueError("Every attributed media turn must reference its audio range.")
    audio_paths = {turn.audio_path for turn in referenced}
    if len(audio_paths) != 1:
        raise ValueError("Attributed media turns must reference one audio file.")
    audio_path = next(iter(audio_paths))
    if audio_path is None:
        raise ValueError("Attributed media turns must reference one audio file.")

    for turn in referenced:
        audio_start = float(turn.audio_start_seconds or 0.0)
        audio_end = float(turn.audio_end_seconds or 0.0)
        if (
            not math.isfinite(audio_start)
            or not math.isfinite(audio_end)
            or audio_start < 0.0
            or audio_end < audio_start
        ):
            raise ValueError("Attributed media turn has an invalid audio range.")
    timeline_origins = [
        turn.started_at - float(turn.audio_start_seconds or 0.0)
        for turn in referenced
    ]
    origin_tolerance = max(
        1.0 / max(1, min(turn.sample_rate for turn in referenced)),
        1e-4,
    )
    if max(timeline_origins) - min(timeline_origins) > origin_tolerance:
        raise ValueError("Attributed media turns have inconsistent timeline origins.")
    timeline_origin = sum(timeline_origins) / len(timeline_origins)
    inferred_duration = max(
        float(turn.audio_end_seconds or 0.0) for turn in referenced
    )
    audio_duration = inferred_duration if duration_seconds is None else duration_seconds
    if not math.isfinite(audio_duration) or audio_duration < 0.0:
        raise ValueError("Attributed media duration must be finite and non-negative.")
    if inferred_duration > audio_duration + origin_tolerance:
        raise ValueError("Attributed media turns extend beyond the media duration.")
    return _AttributedMediaContext(
        turns=referenced,
        audio_path=audio_path,
        duration_seconds=audio_duration,
        timeline_origin=timeline_origin,
    )


def decode_timed_media(
    audio_path: str,
    model,  # type: ignore[no-untyped-def]
    *,
    duration_seconds: float,
) -> TimedWordTranscript:
    """Decode a whole media file once without assigning words to speakers."""

    audio_path = _artifact_string(audio_path, "audio_path")
    audio_duration = _finite_artifact_number(
        duration_seconds, "duration_seconds"
    )
    if audio_duration < 0.0:
        raise ValueError("Timed-word transcript duration cannot be negative.")
    segments, info = _transcribe_with_optional_kwargs(
        model,
        audio_path,
        {
            "language": None,
            "vad_filter": False,
            "condition_on_previous_text": True,
            "word_timestamps": True,
            "beam_size": TRANSCRIPTION_BEAM_SIZE,
        },
        ("word_timestamps", "condition_on_previous_text", "beam_size"),
    )
    words: list[TimedWordToken] = []
    for segment in list(segments):
        timed_words = list(getattr(segment, "words", None) or [])
        if timed_words:
            word_count_before_segment = len(words)
            for word in timed_words:
                text = str(getattr(word, "word", ""))
                if not text.strip():
                    continue
                raw_start_value = getattr(word, "start", None)
                raw_end_value = getattr(word, "end", None)
                if raw_start_value is None or raw_end_value is None:
                    raise _WordTimestampsUnavailable(
                        "Whisper returned a word without timestamps."
                    )
                try:
                    raw_start = float(raw_start_value)
                    raw_end = float(raw_end_value)
                except (TypeError, ValueError) as exc:
                    raise _WordTimestampsUnavailable(
                        "Whisper returned a non-numeric word timestamp."
                    ) from exc
                if (
                    not math.isfinite(raw_start)
                    or not math.isfinite(raw_end)
                    or raw_end < raw_start
                ):
                    raise _WordTimestampsUnavailable(
                        "Whisper returned an invalid word timestamp."
                    )
                timestamp_tolerance = (
                    TIMED_MEDIA_WORD_TIMESTAMP_TOLERANCE_SECONDS
                )
                if (
                    raw_start < -timestamp_tolerance
                    or raw_start > audio_duration + timestamp_tolerance
                    or raw_end < -timestamp_tolerance
                    or raw_end > audio_duration + timestamp_tolerance
                ):
                    raise _WordTimestampsUnavailable(
                        "Whisper returned a word timestamp outside the decoded "
                        "audio window."
                    )
                word_start = min(audio_duration, max(0.0, raw_start))
                word_end = min(audio_duration, max(word_start, raw_end))
                words.append(TimedWordToken(word_start, word_end, text))
            if (
                len(words) == word_count_before_segment
                and str(getattr(segment, "text", "")).strip()
            ):
                raise _WordTimestampsUnavailable(
                    "Whisper returned voiced text without usable timed words."
                )
            continue
        if str(getattr(segment, "text", "")).strip():
            raise _WordTimestampsUnavailable(
                "Whisper did not return word timestamps for a voiced segment."
            )

    raw_language = getattr(info, "language", None)
    language = None if raw_language is None else str(raw_language)
    raw_probability = getattr(info, "language_probability", None)
    language_probability = (
        None
        if raw_probability is None
        else _finite_artifact_number(raw_probability, "language_probability")
    )
    transcript = TimedWordTranscript(
        audio_path=audio_path,
        duration_seconds=audio_duration,
        words=tuple(words),
        recognized_at=time.time(),
        language=language,
        language_probability=language_probability,
    )
    _validate_timed_word_transcript(transcript)
    return transcript


def build_chunked_timed_media_windows(
    duration_seconds: float,
    *,
    core_seconds: float = DEFAULT_TIMED_MEDIA_CORE_SECONDS,
    context_seconds: float = DEFAULT_TIMED_MEDIA_CONTEXT_SECONDS,
) -> tuple[TimedMediaDecodeWindow, ...]:
    """Build continuous cores whose padded decode windows are at most 30 seconds."""

    duration = _finite_chunk_number(duration_seconds, "duration_seconds")
    core = _finite_chunk_number(core_seconds, "core_seconds")
    context = _finite_chunk_number(context_seconds, "context_seconds")
    if duration < 0.0:
        raise ValueError("Chunked media duration cannot be negative.")
    if core <= 0.0:
        raise ValueError("Chunked media core_seconds must be positive.")
    if context < 0.0:
        raise ValueError("Chunked media context_seconds cannot be negative.")
    if core + (2.0 * context) > MAX_TIMED_MEDIA_CHUNK_SECONDS + 1e-9:
        raise ValueError(
            "Chunked media core plus both context sides must not exceed "
            f"{MAX_TIMED_MEDIA_CHUNK_SECONDS:g} seconds."
        )
    if duration == 0.0:
        return ()

    total_windows = max(1, math.ceil(duration / core))
    windows: list[TimedMediaDecodeWindow] = []
    for index in range(total_windows):
        core_start = min(duration, index * core)
        core_end = min(duration, (index + 1) * core)
        if core_end <= core_start:
            continue
        windows.append(
            TimedMediaDecodeWindow(
                core_start=core_start,
                core_end=core_end,
                decode_start=max(0.0, core_start - context),
                decode_end=min(duration, core_end + context),
            )
        )
    return tuple(windows)


def decode_timed_windows(
    audio_path: str,
    model,  # type: ignore[no-untyped-def]
    *,
    duration_seconds: float,
    windows: Sequence[TimedMediaDecodeWindow],
    progress_callback: Callable[[int, int], None] | None = None,
    cancellation_check: Callable[[], bool] | None = None,
) -> TimedWordTranscript:
    """Decode padded windows and keep only words owned by their core intervals."""

    source_audio_path = _artifact_string(audio_path, "audio_path")
    duration = _finite_chunk_number(duration_seconds, "duration_seconds")
    if duration < 0.0:
        raise ValueError("Chunked media duration cannot be negative.")
    decode_windows = tuple(windows)
    if duration > 0.0 and not decode_windows:
        raise ValueError(
            "Chunked media decode requires at least one window for non-empty audio."
        )
    _validate_timed_media_decode_windows(decode_windows, duration)

    owned_words: list[_OwnedWindowWord] = []
    language_records: list[tuple[str | None, float | None]] = []
    total_windows = len(decode_windows)
    for window_offset, window in enumerate(decode_windows):
        window_index = window_offset + 1
        if cancellation_check is not None and cancellation_check():
            raise concurrent.futures.CancelledError(
                f"Chunked media decode cancelled before window {window_index}."
            )

        wav_path: Path | None = None
        try:
            wav_path, actual_decode_start, actual_decode_duration = (
                _write_timed_media_decode_window(source_audio_path, window)
            )
            chunk_transcript = decode_timed_media(
                str(wav_path),
                model,
                duration_seconds=actual_decode_duration,
            )
            language_records.append(
                (
                    chunk_transcript.language,
                    chunk_transcript.language_probability,
                )
            )
            is_last_window = window_offset == total_windows - 1
            for word_index, word in enumerate(chunk_transcript.words):
                absolute_start = min(
                    duration,
                    max(0.0, actual_decode_start + word.started_at),
                )
                absolute_end = min(
                    duration,
                    max(absolute_start, actual_decode_start + word.ended_at),
                )
                midpoint = absolute_start + ((absolute_end - absolute_start) / 2.0)
                if midpoint < window.core_start:
                    continue
                if midpoint > window.core_end or (
                    midpoint == window.core_end and not is_last_window
                ):
                    continue
                owned_words.append(
                    _OwnedWindowWord(
                        token=TimedWordToken(
                            started_at=absolute_start,
                            ended_at=absolute_end,
                            text=word.text,
                        ),
                        window_index=window_offset,
                        word_index=word_index,
                        core_start=window.core_start,
                        core_end=window.core_end,
                    )
                )
        except concurrent.futures.CancelledError:
            raise
        except Exception as exc:
            detail = str(exc).strip() or type(exc).__name__
            if isinstance(exc, MemoryError) or any(
                marker in detail.lower()
                for marker in ("out of memory", "bad allocation", "bad_alloc")
            ):
                detail = f"ASR ran out of memory: {detail}"
            raise ChunkedTimedMediaDecodeError(
                (
                    f"Timed-word decode failed in window {window_index}/"
                    f"{total_windows} (core {window.core_start:.3f}–"
                    f"{window.core_end:.3f}s, decode {window.decode_start:.3f}–"
                    f"{window.decode_end:.3f}s): {detail}. Discard the partial "
                    "chunked transcript and fall back for the whole file."
                ),
                window_index=window_index,
                total_windows=total_windows,
                window=window,
            ) from exc
        finally:
            if wav_path is not None:
                wav_path.unlink(missing_ok=True)

        if cancellation_check is not None and cancellation_check():
            raise concurrent.futures.CancelledError(
                f"Chunked media decode cancelled after window {window_index}."
            )
        if progress_callback is not None:
            progress_callback(window_index, total_windows)

    deduplicated_words = _deduplicate_owned_window_words(owned_words)
    language, language_probability = _aggregate_window_languages(
        language_records,
        deduplicated_words,
    )
    transcript = TimedWordTranscript(
        audio_path=source_audio_path,
        duration_seconds=duration,
        words=tuple(candidate.token for candidate in deduplicated_words),
        recognized_at=time.time(),
        language=language,
        language_probability=language_probability,
    )
    _validate_timed_word_transcript(transcript)
    return transcript


def decode_chunked_timed_media(
    audio_path: str,
    model,  # type: ignore[no-untyped-def]
    *,
    duration_seconds: float,
    core_seconds: float = DEFAULT_TIMED_MEDIA_CORE_SECONDS,
    context_seconds: float = DEFAULT_TIMED_MEDIA_CONTEXT_SECONDS,
    progress_callback: Callable[[int, int], None] | None = None,
    cancellation_check: Callable[[], bool] | None = None,
) -> TimedWordTranscript:
    """Decode one long file as continuous cores with overlapping context."""

    windows = build_chunked_timed_media_windows(
        duration_seconds,
        core_seconds=core_seconds,
        context_seconds=context_seconds,
    )
    return decode_timed_windows(
        audio_path,
        model,
        duration_seconds=duration_seconds,
        windows=windows,
        progress_callback=progress_callback,
        cancellation_check=cancellation_check,
    )


def _finite_chunk_number(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Chunked media {field} must be numeric.")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"Chunked media {field} must be finite.")
    return result


def _validate_timed_media_decode_windows(
    windows: Sequence[TimedMediaDecodeWindow],
    duration_seconds: float,
) -> None:
    previous_core_end: float | None = None
    for index, window in enumerate(windows, start=1):
        if not isinstance(window, TimedMediaDecodeWindow):
            raise ValueError(f"Timed media decode window {index} has an invalid type.")
        core_start = _finite_chunk_number(window.core_start, "window.core_start")
        core_end = _finite_chunk_number(window.core_end, "window.core_end")
        decode_start = _finite_chunk_number(
            window.decode_start, "window.decode_start"
        )
        decode_end = _finite_chunk_number(window.decode_end, "window.decode_end")
        if (
            core_start < 0.0
            or core_end <= core_start
            or decode_start < 0.0
            or decode_end <= decode_start
            or decode_start > core_start
            or decode_end < core_end
            or decode_end > duration_seconds
        ):
            raise ValueError(f"Timed media decode window {index} has invalid bounds.")
        if previous_core_end is not None and core_start < previous_core_end:
            raise ValueError(
                "Timed media decode window cores must be ordered and non-overlapping."
            )
        previous_core_end = core_end


def _write_timed_media_decode_window(
    audio_path: str,
    window: TimedMediaDecodeWindow,
) -> tuple[Path, float, float]:
    temp = tempfile.NamedTemporaryFile(
        prefix="pretty-listener-window-", suffix=".wav", delete=False
    )
    path = Path(temp.name)
    temp.close()
    try:
        with wave.open(audio_path, "rb") as source:
            sample_rate = source.getframerate()
            if sample_rate <= 0:
                raise RuntimeError("Referenced audio has an invalid sample rate.")
            start_frame = max(
                0,
                min(source.getnframes(), round(window.decode_start * sample_rate)),
            )
            end_frame = max(
                start_frame,
                min(source.getnframes(), round(window.decode_end * sample_rate)),
            )
            if end_frame <= start_frame:
                raise RuntimeError("Referenced audio window contains no samples.")
            source.setpos(start_frame)
            pcm_bytes = source.readframes(end_frame - start_frame)
            channels = source.getnchannels()
            sample_width = source.getsampwidth()

        with wave.open(str(path), "wb") as target:
            target.setnchannels(channels)
            target.setsampwidth(sample_width)
            target.setframerate(sample_rate)
            target.writeframes(pcm_bytes)
        return (
            path,
            start_frame / sample_rate,
            (end_frame - start_frame) / sample_rate,
        )
    except Exception:
        path.unlink(missing_ok=True)
        raise


def _deduplicate_owned_window_words(
    words: Sequence[_OwnedWindowWord],
) -> list[_OwnedWindowWord]:
    ordered = sorted(
        words,
        key=lambda candidate: (
            candidate.token.started_at,
            candidate.token.ended_at,
            candidate.window_index,
            candidate.word_index,
        ),
    )
    kept: list[_OwnedWindowWord] = []
    for candidate in ordered:
        duplicate_index: int | None = None
        for index in range(len(kept) - 1, -1, -1):
            existing = kept[index]
            if (
                existing.token.ended_at
                < candidate.token.started_at - TIMED_MEDIA_SEAM_DEDUP_SECONDS
            ):
                break
            if _are_seam_duplicate_words(existing, candidate):
                duplicate_index = index
                break
        if duplicate_index is None:
            kept.append(candidate)
            continue
        existing = kept[duplicate_index]
        if (candidate.window_index, candidate.word_index) < (
            existing.window_index,
            existing.word_index,
        ):
            kept[duplicate_index] = candidate
    return sorted(
        kept,
        key=lambda candidate: (
            candidate.token.started_at,
            candidate.token.ended_at,
            candidate.window_index,
            candidate.word_index,
        ),
    )


def _are_seam_duplicate_words(
    left: _OwnedWindowWord,
    right: _OwnedWindowWord,
) -> bool:
    first, second = sorted((left, right), key=lambda candidate: candidate.window_index)
    if second.window_index - first.window_index != 1:
        return False
    if not math.isclose(first.core_end, second.core_start, abs_tol=1e-9):
        return False
    first_text = _normalized_word_for_deduplication(first.token.text)
    second_text = _normalized_word_for_deduplication(second.token.text)
    if not first_text or first_text != second_text:
        return False

    overlap = min(first.token.ended_at, second.token.ended_at) - max(
        first.token.started_at, second.token.started_at
    )
    first_duration = max(0.0, first.token.ended_at - first.token.started_at)
    second_duration = max(0.0, second.token.ended_at - second.token.started_at)
    minimum_duration = min(first_duration, second_duration)
    substantially_overlapping = (
        overlap > 0.0
        and minimum_duration > 0.0
        and overlap / minimum_duration >= 0.5
    )
    # Timestamp proximity alone is not enough: rapid repetitions such as
    # ``no no`` can legitimately touch at a chunk seam.  Ownership already
    # removes most duplicate observations, so only collapse tokens whose
    # decoded time spans materially overlap.
    return substantially_overlapping


def _normalized_word_for_deduplication(text: str) -> str:
    return "".join(character for character in text.casefold() if character.isalnum())


def _aggregate_window_languages(
    records: Sequence[tuple[str | None, float | None]],
    words: Sequence[_OwnedWindowWord],
) -> tuple[str | None, float | None]:
    owned_counts: dict[int, int] = {}
    for word in words:
        owned_counts[word.window_index] = owned_counts.get(word.window_index, 0) + 1

    language_weights: dict[str, int] = {}
    first_indexes: dict[str, int] = {}
    for index, (language, _probability) in enumerate(records):
        if language is None:
            continue
        weight = owned_counts.get(index, 0)
        if weight <= 0:
            continue
        language_weights[language] = language_weights.get(language, 0) + weight
        first_indexes.setdefault(language, index)

    if not language_weights:
        return next(
            (
                (language, probability)
                for language, probability in records
                if language is not None
            ),
            (None, None),
        )

    language = min(
        language_weights,
        key=lambda candidate: (
            -language_weights[candidate],
            first_indexes[candidate],
            candidate,
        ),
    )
    probability_total = 0.0
    probability_weight = 0
    for index, (candidate, probability) in enumerate(records):
        if candidate != language or probability is None:
            continue
        weight = owned_counts.get(index, 0)
        if weight <= 0:
            continue
        probability_total += probability * weight
        probability_weight += weight
    return (
        language,
        None
        if probability_weight == 0
        else probability_total / probability_weight,
    )


def decode_timed_media_job(
    audio_path: str,
    model_size: str,
    device: str,
    compute_type: str,
    device_index: int,
    duration_seconds: float,
    model_path: str | None = None,
    cancellation_event: Any | None = None,
) -> TimedWordTranscript:
    """Process-safe entry point for a reusable whole-file Whisper decode."""

    if _is_parakeet_model(model_size):
        from .parakeet_transcription import decode_parakeet_timed_media

        return decode_parakeet_timed_media(
            audio_path,
            duration_seconds=duration_seconds,
            runtime=_resolve_parakeet_job_runtime(model_path),
            profile="auto",
            cancellation_check=(
                None
                if cancellation_event is None
                else cancellation_event.is_set
            ),
        )

    model = _load_model(
        model_size,
        device,
        compute_type,
        device_index,
        model_path=model_path,
    )
    return decode_timed_media(
        audio_path,
        model,
        duration_seconds=duration_seconds,
    )


def decode_chunked_timed_media_job(
    audio_path: str,
    model_size: str,
    device: str,
    compute_type: str,
    device_index: int,
    duration_seconds: float,
    core_seconds: float = DEFAULT_TIMED_MEDIA_CORE_SECONDS,
    context_seconds: float = DEFAULT_TIMED_MEDIA_CONTEXT_SECONDS,
    model_path: str | None = None,
    cancellation_event: Any | None = None,
) -> TimedWordTranscript:
    """Process-safe entry point that loads one model for all decode windows."""

    if _is_parakeet_model(model_size):
        from .parakeet_transcription import decode_parakeet_timed_media

        return decode_parakeet_timed_media(
            audio_path,
            duration_seconds=duration_seconds,
            runtime=_resolve_parakeet_job_runtime(model_path),
            profile="chunks_59_0_5",
            cancellation_check=(
                None
                if cancellation_event is None
                else cancellation_event.is_set
            ),
        )

    model = _load_model(
        model_size,
        device,
        compute_type,
        device_index,
        model_path=model_path,
    )
    return decode_chunked_timed_media(
        audio_path,
        model,
        duration_seconds=duration_seconds,
        core_seconds=core_seconds,
        context_seconds=context_seconds,
    )


def transcribe_attributed_chunks_job(
    turns: list[SpeakerTurn],
    model_size: str,
    device: str,
    compute_type: str,
    device_index: int,
    job_id: str,
    dialog_id: int,
    label: str,
    duration_seconds: float | None = None,
    core_seconds: float = DEFAULT_TIMED_MEDIA_CORE_SECONDS,
    context_seconds: float = DEFAULT_TIMED_MEDIA_CONTEXT_SECONDS,
    event_queue: Any | None = None,
    model_path: str | None = None,
    cancellation_event: Any | None = None,
) -> list[TranscriptionResult]:
    """Process-safe atomic decode and attribution of one long media file."""

    if not turns:
        return []
    context = _attributed_media_context(turns, duration_seconds)
    if _is_parakeet_model(model_size):
        from .parakeet_transcription import (
            PARAKEET_LONG_CORE_SECONDS,
            decode_parakeet_timed_media,
        )

        total_windows = max(
            1,
            math.ceil(context.duration_seconds / PARAKEET_LONG_CORE_SECONDS),
        )
        _emit_processing_progress(
            event_queue,
            job_id,
            "media_import",
            "transcribing",
            0,
            total_windows,
            45,
            label,
            f"0/{total_windows} Parakeet chunks",
        )

        def parakeet_progress(completed: int, total: int) -> None:
            percent = 45 + round((completed / max(1, total)) * 50)
            _emit_processing_progress(
                event_queue,
                job_id,
                "media_import",
                "transcribing",
                completed,
                total,
                min(95, percent),
                label,
                f"{completed}/{total} Parakeet chunks",
            )

        def parakeet_cancelled() -> bool:
            if cancellation_event is None:
                return False
            try:
                return bool(cancellation_event.is_set())
            except Exception:
                return False

        transcript = decode_parakeet_timed_media(
            context.audio_path,
            duration_seconds=context.duration_seconds,
            runtime=_resolve_parakeet_job_runtime(model_path),
            profile="chunks_59_0_5",
            progress_callback=parakeet_progress,
            cancellation_check=parakeet_cancelled,
        )
        results = attribute_timed_media(turns, transcript)
        _emit_processing_progress(
            event_queue,
            job_id,
            "media_import",
            "done",
            total_windows,
            total_windows,
            100,
            label,
            f"{len(results)} utterances",
        )
        return results

    windows = build_chunked_timed_media_windows(
        context.duration_seconds,
        core_seconds=core_seconds,
        context_seconds=context_seconds,
    )
    total_windows = len(windows)
    _emit_processing_progress(
        event_queue,
        job_id,
        "media_import",
        "transcribing",
        0,
        total_windows,
        45,
        label,
        f"0/{total_windows} chunks",
    )
    model = _load_model(
        model_size,
        device,
        compute_type,
        device_index,
        model_path=model_path,
    )

    def progress_callback(completed: int, total: int) -> None:
        percent = 45 + round((completed / max(1, total)) * 50)
        _emit_processing_progress(
            event_queue,
            job_id,
            "media_import",
            "transcribing",
            completed,
            total,
            min(95, percent),
            label,
            f"{completed}/{total} chunks",
        )

    def cancellation_check() -> bool:
        if cancellation_event is None:
            return False
        try:
            return bool(cancellation_event.is_set())
        except Exception:
            return False

    transcript = decode_timed_windows(
        context.audio_path,
        model,
        duration_seconds=context.duration_seconds,
        windows=windows,
        progress_callback=progress_callback,
        cancellation_check=cancellation_check,
    )
    results = attribute_timed_media(turns, transcript)
    _emit_processing_progress(
        event_queue,
        job_id,
        "media_import",
        "done",
        total_windows,
        total_windows,
        100,
        label,
        f"{len(results)} utterances",
    )
    return results


def transcribe_attributed_media_job(
    turns: list[SpeakerTurn],
    model_size: str,
    device: str,
    compute_type: str,
    device_index: int,
    job_id: str,
    dialog_id: int,
    label: str,
    duration_seconds: float | None = None,
    event_queue: Any | None = None,
    model_path: str | None = None,
    cancellation_event: Any | None = None,
) -> list[TranscriptionResult]:
    if _is_parakeet_model(model_size):
        if not turns:
            return []
        from .parakeet_transcription import (
            PARAKEET_LONG_CORE_SECONDS,
            PARAKEET_SHORT_CORE_SECONDS,
            PARAKEET_SHORT_MEDIA_SECONDS,
            decode_parakeet_timed_media,
        )

        context = _attributed_media_context(turns, duration_seconds)
        if context.duration_seconds <= PARAKEET_SHORT_MEDIA_SECONDS:
            if context.duration_seconds <= PARAKEET_SHORT_CORE_SECONDS:
                total_units = 1
                detail = "Parakeet whole file"
            else:
                total_units = 1 + max(
                    1,
                    math.ceil(
                        context.duration_seconds / PARAKEET_SHORT_CORE_SECONDS
                    ),
                )
                detail = "Parakeet whole + 29/0.5"
        else:
            total_units = max(
                1,
                math.ceil(context.duration_seconds / PARAKEET_LONG_CORE_SECONDS),
            )
            detail = "Parakeet 59/0.5"
        _emit_processing_progress(
            event_queue,
            job_id,
            "media_import",
            "transcribing",
            0,
            total_units,
            45,
            label,
            detail,
        )

        def parakeet_progress(completed: int, total: int) -> None:
            percent = 45 + round((completed / max(1, total)) * 50)
            _emit_processing_progress(
                event_queue,
                job_id,
                "media_import",
                "transcribing",
                completed,
                total,
                min(95, percent),
                label,
                f"{completed}/{total} Parakeet windows",
            )

        def parakeet_cancelled() -> bool:
            if cancellation_event is None:
                return False
            try:
                return bool(cancellation_event.is_set())
            except Exception:
                return False

        runtime = _resolve_parakeet_job_runtime(model_path)
        try:
            transcript = decode_parakeet_timed_media(
                context.audio_path,
                duration_seconds=context.duration_seconds,
                runtime=runtime,
                profile="auto",
                progress_callback=parakeet_progress,
                cancellation_check=parakeet_cancelled,
            )
            results = attribute_timed_media(turns, transcript)
        except Exception as exc:
            from .parakeet_transcription import (
                ParakeetCancelledError,
                ParakeetTranscriptionError,
            )

            if isinstance(exc, ParakeetCancelledError) or not isinstance(
                exc, ParakeetTranscriptionError
            ):
                raise
            get_logger().warning(
                "Parakeet attributed decode failed; retrying the whole file "
                "as one atomic batch of exact speaker turns job_id=%s "
                "label=%s: %s",
                job_id,
                label,
                exc,
            )
            results = _transcribe_parakeet_turns(
                turns,
                model_path=model_path,
                cancellation_check=parakeet_cancelled,
                runtime=runtime,
            )
        _emit_processing_progress(
            event_queue,
            job_id,
            "media_import",
            "done",
            total_units,
            total_units,
            100,
            label,
            f"{len(results)} utterances",
        )
        return results

    _emit_processing_progress(
        event_queue,
        job_id,
        "media_import",
        "transcribing",
        0,
        1,
        45,
        label,
        "whole file",
    )
    model = _load_model(
        model_size,
        device,
        compute_type,
        device_index,
        model_path=model_path,
    )
    try:
        results = _transcribe_attributed_media(
            turns,
            model,
            duration_seconds=duration_seconds,
        )
    except _WordTimestampsUnavailable:
        get_logger().warning(
            "word timestamps unavailable; falling back to per-turn transcription "
            "job_id=%s label=%s turns=%s",
            job_id,
            label,
            len(turns),
        )
        results = [_transcribe_turn(turn, model) for turn in turns]
    _emit_processing_progress(
        event_queue,
        job_id,
        "media_import",
        "done",
        1,
        1,
        100,
        label,
        f"{len(results)} utterances",
    )
    return results


def _reference_live_batch_turns(
    batch: AudioBatch,
    turns: Sequence[SpeakerTurn],
    audio_path: str,
) -> tuple[list[SpeakerTurn], float]:
    """Reference live turns to one temporary WAV on the batch clock."""

    if batch.sample_rate <= 0:
        raise ValueError("Live batch sample rate must be positive.")
    if len(batch.pcm_bytes) % SAMPLE_WIDTH_BYTES:
        raise ValueError("Live batch PCM must contain complete 16-bit samples.")
    duration_seconds = len(batch.pcm_bytes) / (
        batch.sample_rate * SAMPLE_WIDTH_BYTES
    )
    referenced: list[SpeakerTurn] = []
    for turn in turns:
        if turn.source != batch.source:
            raise ValueError("Live turns must have the same source as their batch.")
        if turn.sample_rate != batch.sample_rate:
            raise ValueError("Live turns must use the batch sample rate.")
        relative_start = turn.started_at - batch.started_at
        relative_end = turn.ended_at - batch.started_at
        if (
            not math.isfinite(relative_start)
            or not math.isfinite(relative_end)
            or relative_end < relative_start
        ):
            raise ValueError("Live turn has invalid timeline bounds.")
        audio_start = min(duration_seconds, max(0.0, relative_start))
        audio_end = min(duration_seconds, max(audio_start, relative_end))
        referenced.append(
            replace(
                turn,
                started_at=batch.started_at + audio_start,
                ended_at=batch.started_at + audio_end,
                audio_path=audio_path,
                audio_start_seconds=audio_start,
                audio_end_seconds=audio_end,
            )
        )
    return referenced, duration_seconds


def transcribe_live_attributed_job(
    batch: AudioBatch,
    turns: list[SpeakerTurn],
    model_size: str,
    device: str,
    compute_type: str,
    device_index: int,
    job_id: str,
    dialog_id: int,
    label: str,
    event_queue: Any | None = None,
    model_path: str | None = None,
    cancellation_event: Any | None = None,
) -> list[TranscriptionResult]:
    """Decode one complete live batch, then attribute its timed words.

    The job never publishes individual turn results.  If word timestamps are
    unavailable, it discards the timed decode and atomically retries every
    exact turn.  All other failures propagate without returning partial text.
    """

    del dialog_id  # Speaker assignment is planned by the preceding live analysis.
    if not turns:
        return []
    kind: ProcessingKind = "live_batch"
    effective_label = label or _batch_label(batch)
    _emit_processing_progress(
        event_queue,
        job_id,
        kind,
        "transcribing",
        0,
        1,
        45,
        effective_label,
        "whole live batch",
    )

    def cancelled() -> bool:
        if cancellation_event is None:
            return False
        try:
            return bool(cancellation_event.is_set())
        except Exception:
            return False

    wav_path = _write_temp_wav(batch)
    try:
        referenced_turns, duration_seconds = _reference_live_batch_turns(
            batch,
            turns,
            str(wav_path),
        )
        if cancelled():
            raise concurrent.futures.CancelledError(
                "Live attributed transcription was cancelled before decoding."
            )

        model = None
        try:
            if _is_parakeet_model(model_size):
                from .parakeet_transcription import decode_parakeet_timed_media

                transcript = decode_parakeet_timed_media(
                    str(wav_path),
                    duration_seconds=duration_seconds,
                    runtime=_resolve_parakeet_job_runtime(model_path),
                    profile="whole_file",
                    cancellation_check=cancelled,
                )
            else:
                model = _load_model(
                    model_size,
                    device,
                    compute_type,
                    device_index,
                    model_path=model_path,
                )
                transcript = decode_timed_media(
                    str(wav_path),
                    model,
                    duration_seconds=duration_seconds,
                )
        except _WordTimestampsUnavailable:
            if cancelled():
                raise concurrent.futures.CancelledError(
                    "Live attributed transcription was cancelled before fallback."
                )
            _emit_processing_progress(
                event_queue,
                job_id,
                kind,
                "transcribing",
                0,
                len(referenced_turns),
                45,
                effective_label,
                "word timestamps unavailable; exact-turn fallback",
            )
            if _is_parakeet_model(model_size):
                results = _transcribe_parakeet_turns(
                    referenced_turns,
                    model_path=model_path,
                    cancellation_check=cancelled,
                )
            else:
                if model is None:
                    raise RuntimeError("Whisper model was not loaded for live fallback.")
                results = []
                for turn in referenced_turns:
                    if cancelled():
                        raise concurrent.futures.CancelledError(
                            "Live attributed transcription was cancelled during fallback."
                        )
                    results.append(_transcribe_turn(turn, model))
        else:
            if cancelled():
                raise concurrent.futures.CancelledError(
                    "Live attributed transcription was cancelled after decoding."
                )
            results = attribute_timed_media(referenced_turns, transcript)

        _emit_processing_progress(
            event_queue,
            job_id,
            kind,
            "done",
            1,
            1,
            100,
            effective_label,
            f"{len(results)} utterances",
        )
        return results
    finally:
        wav_path.unlink(missing_ok=True)


def _transcribe_attributed_media(
    turns: list[SpeakerTurn],
    model,  # type: ignore[no-untyped-def]
    *,
    duration_seconds: float | None = None,
) -> list[TranscriptionResult]:
    """Transcribe a media file once and attribute timed text to speaker turns."""
    if not turns:
        return []
    context = _attributed_media_context(turns, duration_seconds)
    transcript = decode_timed_media(
        context.audio_path,
        model,
        duration_seconds=context.duration_seconds,
    )
    return attribute_timed_media(turns, transcript)


def attribute_timed_media(
    turns: Sequence[SpeakerTurn],
    transcript: TimedWordTranscript,
) -> list[TranscriptionResult]:
    """Assign one reusable timed-word transcript to a speaker-turn timeline."""

    _validate_timed_word_transcript(transcript)
    if not turns:
        return []
    context = _attributed_media_context(turns, transcript.duration_seconds)
    if os.path.normcase(os.path.abspath(context.audio_path)) != os.path.normcase(
        os.path.abspath(transcript.audio_path)
    ):
        raise ValueError(
            "Speaker turns and timed-word transcript reference different audio files."
        )
    referenced = context.turns
    timeline_origin = context.timeline_origin
    pieces = [
        _AttributedTextPiece(
            started_at=word.started_at,
            ended_at=word.ended_at,
            text=word.text,
            turn_index=_nearest_speaker_turn_index(
                referenced,
                word.started_at,
                word.ended_at,
            ),
        )
        for word in transcript.words
    ]

    if not pieces:
        return []
    pieces = _recover_connected_unattributed_pieces(referenced, pieces)
    groups: list[dict[str, object]] = []
    for piece in pieces:
        turn = referenced[piece.turn_index] if piece.turn_index is not None else None
        identity: tuple[str, int] = (
            ("unknown", 0)
            if turn is None
            else (
                ("cluster", turn.local_cluster_id)
                if turn.local_cluster_id is not None
                else ("turn", piece.turn_index)
            )
        )
        if (
            groups
            and groups[-1]["identity"] == identity
            and piece.started_at - float(groups[-1]["ended_at"]) <= 1.5
            and piece.ended_at - float(groups[-1]["started_at"])
            <= ATTRIBUTED_MAX_GROUP_DURATION_SECONDS
        ):
            groups[-1]["ended_at"] = piece.ended_at
            group_text = groups[-1]["text"]
            if isinstance(group_text, list):
                group_text.append(piece.text)
            group_turn_indexes = groups[-1]["turn_indexes"]
            if (
                isinstance(group_turn_indexes, list)
                and piece.turn_index is not None
                and piece.turn_index not in group_turn_indexes
            ):
                group_turn_indexes.append(piece.turn_index)
            continue
        groups.append(
            {
                "started_at": piece.started_at,
                "ended_at": piece.ended_at,
                "identity": identity,
                "text": [piece.text],
                "turn_index": piece.turn_index,
                "turn_indexes": (
                    [piece.turn_index] if piece.turn_index is not None else []
                ),
            }
        )

    results: list[TranscriptionResult] = []
    for group in groups:
        text_parts = group["text"]
        if not isinstance(text_parts, list):
            continue
        text = "".join(str(part) for part in text_parts).strip()
        if not text:
            continue
        raw_turn_indexes = group["turn_indexes"]
        turn_indexes = (
            [int(index) for index in raw_turn_indexes if isinstance(index, int)]
            if isinstance(raw_turn_indexes, list)
            else []
        )
        turn = (
            max(
                (referenced[index] for index in turn_indexes),
                key=lambda candidate: (
                    int(candidate.is_confident_voiceprint),
                    candidate.voiceprint_window_count,
                    float(candidate.speech_duration or 0.0),
                    candidate.duration_ms,
                ),
            )
            if turn_indexes
            else None
        )
        representative = turn or referenced[0]
        results.append(
            TranscriptionResult(
                source=representative.source,
                device_name=representative.device_name,
                started_at=timeline_origin + float(group["started_at"]),
                ended_at=timeline_origin + float(group["ended_at"]),
                recognized_at=transcript.recognized_at,
                language=transcript.language,
                language_probability=transcript.language_probability,
                text=text,
                speaker_voiceprint=(turn.speaker_voiceprint if turn else None),
                clustering_voiceprint=(turn.clustering_voiceprint if turn else None),
                local_cluster_id=(turn.local_cluster_id if turn else None),
                voiceprint_quality=(
                    _voiceprint_quality_for_turn(turn) if turn else None
                ),
                allow_context_speaker_assignment=(turn is not None),
            )
        )
    return results


def _nearest_speaker_turn_index(
    turns: list[SpeakerTurn],
    started_at: float,
    ended_at: float,
    *,
    max_gap_seconds: float = ATTRIBUTED_MAX_NEAREST_GAP_SECONDS,
) -> int | None:
    ranked: list[tuple[float, float, int]] = []
    for index, turn in enumerate(turns):
        turn_start = float(turn.audio_start_seconds or 0.0)
        turn_end = float(turn.audio_end_seconds or turn_start)
        overlap = max(0.0, min(ended_at, turn_end) - max(started_at, turn_start))
        if ended_at < turn_start:
            distance = turn_start - ended_at
        elif started_at > turn_end:
            distance = started_at - turn_end
        else:
            distance = 0.0
        ranked.append((overlap, -distance, -index))
    best_overlap, negative_distance, negative_index = max(ranked)
    if (
        best_overlap <= 0.0
        and -negative_distance > max_gap_seconds
    ):
        return None
    return -negative_index


def _recover_connected_unattributed_pieces(
    turns: list[SpeakerTurn],
    pieces: list[_AttributedTextPiece],
) -> list[_AttributedTextPiece]:
    """Recover quiet words only when they form a chain into attributed speech."""
    recovered = list(pieces)

    def attach(index: int, neighbor_index: int) -> None:
        piece = recovered[index]
        neighbor = recovered[neighbor_index]
        if piece.turn_index is not None or neighbor.turn_index is None:
            return
        if index < neighbor_index:
            chain_gap = neighbor.started_at - piece.ended_at
        else:
            chain_gap = piece.started_at - neighbor.ended_at
        if chain_gap > ATTRIBUTED_WORD_CHAIN_GAP_SECONDS:
            return
        candidate = _nearest_speaker_turn_index(
            turns,
            piece.started_at,
            piece.ended_at,
            max_gap_seconds=ATTRIBUTED_CONTEXT_RECOVERY_GAP_SECONDS,
        )
        if candidate != neighbor.turn_index:
            return
        recovered[index] = replace(piece, turn_index=candidate)

    for index in range(len(recovered) - 2, -1, -1):
        attach(index, index + 1)
    for index in range(1, len(recovered)):
        attach(index, index - 1)
    return recovered


def _turn_to_assignment_result(turn: SpeakerTurn) -> TranscriptionResult:
    return TranscriptionResult(
        source=turn.source,
        device_name=turn.device_name,
        started_at=turn.started_at,
        ended_at=turn.ended_at,
        recognized_at=0.0,
        language=None,
        language_probability=None,
        text="",
        speaker_voiceprint=turn.speaker_voiceprint,
        clustering_voiceprint=turn.clustering_voiceprint,
        local_cluster_id=turn.local_cluster_id,
        voiceprint_quality=_voiceprint_quality_for_turn(turn),
    )


def turns_to_assignment_results(turns: list[SpeakerTurn]) -> list[TranscriptionResult]:
    return [
        _turn_to_assignment_result(turn)
        for turn in turns
        if turn.source == "remote"
        and turn.local_cluster_id is not None
        and (
            turn.speaker_voiceprint
            or turn.clustering_voiceprint
            or turn.diarization_backend == "pyannote-community-1"
        )
    ]


def _emit_assignment_plan(
    event_queue: Any | None,
    job_id: str | None,
    dialog_id: int | None,
    kind: ProcessingKind,
    turns: list[SpeakerTurn],
) -> None:
    if job_id is None or dialog_id is None:
        return
    cluster_results = turns_to_assignment_results(turns)
    if not cluster_results:
        return
    _put_event(
        event_queue,
        SpeakerAssignmentPlan(
            job_id=job_id,
            dialog_id=dialog_id,
            kind=kind,
            cluster_results=cluster_results,
        ),
    )


def _batch_label(batch: AudioBatch) -> str:
    prefix = "remote" if batch.source == "remote" else "self"
    return f"{prefix}: {batch.device_name or 'audio'}"


def _analysis_percent(
    stage: str,
    completed: int,
    total: int | None,
    has_extract: bool,
) -> int:
    ranges = {
        "speech_scan": (10, 15) if has_extract else (0, 20),
        "voiceprint_windows": (25, 20) if has_extract else (20, 25),
        "turn_cutting": (45, 0),
    }
    start, span = ranges.get(stage, (0, 0))
    if total is None or total <= 0:
        fraction = 1.0 if completed else 0.0
    else:
        fraction = completed / total
    return max(0, min(100, start + round(span * fraction)))


def _emit_processing_progress(
    event_queue: Any | None,
    job_id: str | None,
    kind: ProcessingKind,
    stage: str,
    completed_units: int,
    total_units: int | None,
    percent: int | None,
    label: str,
    detail: str | None,
) -> None:
    if job_id is None:
        return
    _put_event(
        event_queue,
        ProcessingProgress(
            job_id=job_id,
            kind=kind,
            stage=stage,  # type: ignore[arg-type]
            completed_units=completed_units,
            total_units=total_units,
            percent=percent,
            label=label,
            detail=detail,
            updated_at=time.time(),
        ),
    )


def _put_event(event_queue: Any | None, event: object) -> None:
    if event_queue is None:
        return
    try:
        event_queue.put(event)
    except Exception:
        return


def _transcribe_turn(turn: SpeakerTurn, model) -> TranscriptionResult:  # type: ignore[no-untyped-def]
    wav_path = _write_temp_wav(turn)
    try:
        segments, info = _transcribe_with_optional_kwargs(
            model,
            str(wav_path),
            {
                "language": None,
                "vad_filter": False,
                "condition_on_previous_text": True,
                "beam_size": TRANSCRIPTION_BEAM_SIZE,
            },
            ("condition_on_previous_text", "beam_size"),
        )
        materialized_segments = list(segments)
        text = " ".join(
            segment_text
            for segment_text in (
                segment.text.strip() for segment in materialized_segments
            )
            if segment_text
        ).strip()
        voiced_segments = [
            segment
            for segment in materialized_segments
            if getattr(segment, "text", "").strip()
        ]
        first_offset = (
            max(0.0, float(getattr(voiced_segments[0], "start", 0.0)))
            if voiced_segments
            else 0.0
        )
        last_offset = (
            max(first_offset, float(getattr(voiced_segments[-1], "end", 0.0)))
            if voiced_segments
            else max(0.0, turn.ended_at - turn.started_at)
        )
        turn_duration = max(0.0, turn.ended_at - turn.started_at)
        result_started_at = turn.started_at + min(first_offset, turn_duration)
        result_ended_at = turn.started_at + min(last_offset, turn_duration)
        return TranscriptionResult(
            source=turn.source,
            device_name=turn.device_name,
            started_at=result_started_at,
            ended_at=max(result_started_at, result_ended_at),
            recognized_at=time.time(),
            language=getattr(info, "language", None),
            language_probability=getattr(info, "language_probability", None),
            text=text,
            speaker_voiceprint=turn.speaker_voiceprint,
            clustering_voiceprint=turn.clustering_voiceprint,
            local_cluster_id=turn.local_cluster_id,
            voiceprint_quality=_voiceprint_quality_for_turn(turn),
        )
    finally:
        wav_path.unlink(missing_ok=True)


def _voiceprint_quality_for_turn(turn: SpeakerTurn) -> dict[str, object]:
    return {
        "duration_ms": turn.duration_ms,
        "local_cluster_id": turn.local_cluster_id,
        "has_voiceprint": (
            turn.speaker_voiceprint is not None
            or turn.clustering_voiceprint is not None
        ),
        "voiceprint_window_count": turn.voiceprint_window_count,
        "speech_duration": turn.speech_duration,
        "merge_reason": turn.merge_reason,
        "is_confident_voiceprint": turn.is_confident_voiceprint,
        "diarization_backend": turn.diarization_backend,
        "diarization_model_revision": turn.diarization_model_revision,
        "authoritative_local_cluster": (
            turn.diarization_backend == "pyannote-community-1"
        ),
    }


TranscriptionOutput = TranscriptionResult | list[TranscriptionResult]
TranscribeCallable = Callable[..., TranscriptionOutput]


def _shutdown_executor(
    executor: concurrent.futures.Executor,
    *,
    wait: bool,
    force: bool,
) -> None:
    processes: list[object] = []
    if force and isinstance(executor, concurrent.futures.ProcessPoolExecutor):
        process_map = getattr(executor, "_processes", None)
        if isinstance(process_map, dict):
            processes = list(process_map.values())
        executor.shutdown(wait=False, cancel_futures=True)
        for process in processes:
            try:
                if process.is_alive():
                    process.terminate()
            except Exception:
                pass
        for process in processes:
            try:
                process.join(timeout=1.0)
                if process.is_alive() and hasattr(process, "kill"):
                    process.kill()
                    process.join(timeout=1.0)
            except Exception:
                pass
        return
    executor.shutdown(wait=wait, cancel_futures=True)


def _executor_process_snapshot(
    executor: concurrent.futures.Executor,
) -> tuple[object, ...]:
    """Capture workers before ProcessPoolExecutor.shutdown clears its map."""

    process_map = getattr(executor, "_processes", None)
    if not isinstance(process_map, dict):
        return ()
    return tuple(process_map.values())


def _defer_event_manager_shutdown(
    event_manager: Any,
    processes: Sequence[object],
) -> None:
    """Keep Manager proxies alive until non-blocking pool shutdown is safe."""

    def shutdown_after_workers() -> None:
        for process in processes:
            while True:
                try:
                    process.join()
                    break
                except Exception:
                    # A live worker must retain its Manager-backed proxies. A
                    # rare transient join failure is safer to retry here than
                    # to invalidate cancellation/progress objects underneath it.
                    time.sleep(0.1)
        try:
            event_manager.shutdown()
        except Exception:
            pass

    threading.Thread(
        target=shutdown_after_workers,
        name="transcription-manager-shutdown",
        daemon=True,
    ).start()


class TranscriptionService:
    def __init__(
        self,
        model_size: str = DEFAULT_MODEL_SIZE,
        device: str = DEFAULT_DEVICE,
        compute_type: str = DEFAULT_COMPUTE_TYPE,
        device_index: int = 0,
        runtime: WhisperRuntime | None = None,
        max_workers: int | None = None,
        transcribe_fn: TranscribeCallable = transcribe_batch,
        download_route: str = "auto",
        download_profile: str = "maximum",
        model_path: str | None = None,
        live_mode: bool = False,
    ) -> None:
        if runtime is not None:
            device = runtime.device
            compute_type = runtime.compute_type
            device_index = runtime.device_index
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type
        self.device_index = device_index
        self.runtime = runtime or WhisperRuntime(
            device=device,
            compute_type=compute_type,
            device_index=device_index,
            label=(
                f"CUDA · {compute_type}"
                if device == "cuda"
                else f"{device.upper()} · {compute_type}"
            ),
            reason="explicit runtime",
        )
        self.live_mode = bool(live_mode)
        self.max_workers = (
            1
            if self.live_mode or self.device == "cuda"
            else max_workers
            or transcription_worker_count(
                model_size,
                self.runtime,
            )
        )
        self._transcribe_fn = transcribe_fn
        self.download_route = download_route
        self.download_profile = download_profile
        self.model_path = model_path
        self._executor: concurrent.futures.Executor | None = None
        self._event_manager = None
        self._event_queue = None
        self._chunk_cancellation_events: dict[str, Any] = {}
        self._parakeet_cancellation_events: dict[str, list[Any]] = {}
        self._lifecycle_lock = threading.RLock()

    def start(self) -> None:
        with self._lifecycle_lock:
            if self._executor is not None:
                return
            if self._transcribe_fn is transcribe_batch:
                context = multiprocessing.get_context("spawn")
                self._event_manager = context.Manager()
                self._event_queue = self._event_manager.Queue()
                self._executor = concurrent.futures.ProcessPoolExecutor(
                    max_workers=self.max_workers,
                    mp_context=context,
                )
            else:
                self._event_queue = queue.Queue()
                self._executor = concurrent.futures.ThreadPoolExecutor(
                    max_workers=self.max_workers
                )

    def submit(
        self,
        batch: AudioBatch,
        dialog_id: int | None = None,
        job_id: str | None = None,
    ) -> concurrent.futures.Future[TranscriptionOutput]:
        self.start()
        if self._executor is None:
            raise RuntimeError("Transcription executor did not start.")
        if self._transcribe_fn is transcribe_batch:
            cancellation_event = (
                self._new_parakeet_cancellation_event(job_id)
                if _is_parakeet_model(self.model_size) and job_id is not None
                else None
            )
            try:
                future = self._executor.submit(
                    self._transcribe_fn,
                    batch,
                    self.model_size,
                    self.device,
                    self.compute_type,
                    self.device_index,
                    job_id,
                    dialog_id,
                    self._event_queue,
                    self.model_path,
                    cancellation_event,
                )
            except BaseException:
                if cancellation_event is not None and job_id is not None:
                    self._forget_parakeet_cancellation_event(
                        job_id, cancellation_event
                    )
                raise
            if cancellation_event is not None and job_id is not None:
                self._track_parakeet_future(job_id, cancellation_event, future)
            return future
        return self._executor.submit(
            self._transcribe_fn,
            batch,
            self.model_size,
            self.device,
            self.compute_type,
        )

    def submit_batch_analysis(
        self,
        batch: AudioBatch,
        dialog_id: int,
        job_id: str,
    ) -> concurrent.futures.Future[list[SpeakerTurn]]:
        self.start()
        if self._executor is None:
            raise RuntimeError("Transcription executor did not start.")
        return self._executor.submit(
            analyze_batch_job,
            batch,
            job_id,
            dialog_id,
            self._event_queue,
        )

    def submit_turn(
        self,
        turn: SpeakerTurn,
        dialog_id: int,
        job_id: str,
        turn_index: int,
        total_turns: int,
        file_index: int | None = None,
        kind: ProcessingKind = "media_import",
        label: str = "",
    ) -> concurrent.futures.Future[TranscriptionResult]:
        self.start()
        if self._executor is None:
            raise RuntimeError("Transcription executor did not start.")
        cancellation_event = (
            self._new_parakeet_cancellation_event(job_id)
            if _is_parakeet_model(self.model_size)
            else None
        )
        try:
            future = self._executor.submit(
                transcribe_turn_job,
                turn,
                self.model_size,
                self.device,
                self.compute_type,
                self.device_index,
                job_id,
                dialog_id,
                kind,
                label,
                file_index,
                turn_index,
                total_turns,
                self._event_queue,
                self.model_path,
                cancellation_event,
            )
        except BaseException:
            if cancellation_event is not None:
                self._forget_parakeet_cancellation_event(
                    job_id, cancellation_event
                )
            raise
        if cancellation_event is not None:
            self._track_parakeet_future(job_id, cancellation_event, future)
        return future

    def submit_turns(
        self,
        turns: list[SpeakerTurn],
        dialog_id: int,
        job_id: str,
        file_index: int | None = None,
        kind: ProcessingKind = "live_batch",
        label: str = "",
    ) -> concurrent.futures.Future[list[TranscriptionResult]]:
        """Submit ordered turns as one job (one Parakeet model load)."""

        self.start()
        if self._executor is None:
            raise RuntimeError("Transcription executor did not start.")
        cancellation_event = (
            self._new_parakeet_cancellation_event(job_id)
            if _is_parakeet_model(self.model_size)
            else None
        )
        try:
            future = self._executor.submit(
                transcribe_turns_job,
                turns,
                self.model_size,
                self.device,
                self.compute_type,
                self.device_index,
                job_id,
                dialog_id,
                kind,
                label,
                file_index,
                self._event_queue,
                self.model_path,
                cancellation_event,
            )
        except BaseException:
            if cancellation_event is not None:
                self._forget_parakeet_cancellation_event(
                    job_id, cancellation_event
                )
            raise
        if cancellation_event is not None:
            self._track_parakeet_future(job_id, cancellation_event, future)
        return future

    def submit_live_attributed(
        self,
        batch: AudioBatch,
        turns: list[SpeakerTurn],
        dialog_id: int,
        job_id: str,
        label: str = "",
    ) -> concurrent.futures.Future[list[TranscriptionResult]]:
        """Submit one atomic timed-word decode for a complete live batch."""

        self.start()
        if self._executor is None:
            raise RuntimeError("Transcription executor did not start.")
        cancellation_event = (
            self._new_parakeet_cancellation_event(job_id)
            if _is_parakeet_model(self.model_size)
            else None
        )
        try:
            future = self._executor.submit(
                transcribe_live_attributed_job,
                batch,
                turns,
                self.model_size,
                self.device,
                self.compute_type,
                self.device_index,
                job_id,
                dialog_id,
                label,
                self._event_queue,
                self.model_path,
                cancellation_event,
            )
        except BaseException:
            if cancellation_event is not None:
                self._forget_parakeet_cancellation_event(
                    job_id,
                    cancellation_event,
                )
            raise
        if cancellation_event is not None:
            self._track_parakeet_future(job_id, cancellation_event, future)
        return future

    def submit_attributed_media(
        self,
        turns: list[SpeakerTurn],
        dialog_id: int,
        job_id: str,
        label: str = "",
        duration_seconds: float | None = None,
    ) -> concurrent.futures.Future[list[TranscriptionResult]]:
        self.start()
        if self._executor is None:
            raise RuntimeError("Transcription executor did not start.")
        cancellation_event = (
            self._new_parakeet_cancellation_event(job_id)
            if _is_parakeet_model(self.model_size)
            else None
        )
        try:
            future = self._executor.submit(
                transcribe_attributed_media_job,
                turns,
                self.model_size,
                self.device,
                self.compute_type,
                self.device_index,
                job_id,
                dialog_id,
                label,
                duration_seconds,
                self._event_queue,
                self.model_path,
                cancellation_event,
            )
        except BaseException:
            if cancellation_event is not None:
                self._forget_parakeet_cancellation_event(
                    job_id, cancellation_event
                )
            raise
        if cancellation_event is not None:
            self._track_parakeet_future(job_id, cancellation_event, future)
        return future

    def submit_attributed_chunks(
        self,
        turns: list[SpeakerTurn],
        dialog_id: int,
        job_id: str,
        label: str = "",
        duration_seconds: float | None = None,
        core_seconds: float = DEFAULT_TIMED_MEDIA_CORE_SECONDS,
        context_seconds: float = DEFAULT_TIMED_MEDIA_CONTEXT_SECONDS,
    ) -> concurrent.futures.Future[list[TranscriptionResult]]:
        """Atomically decode and attribute a long file using padded chunks."""

        with self._lifecycle_lock:
            self.start()
            executor = self._executor
            if executor is None:
                raise RuntimeError("Transcription executor did not start.")
            if self._event_manager is not None:
                cancellation_event = self._event_manager.Event()
            else:
                cancellation_event = threading.Event()
            self._chunk_cancellation_events[job_id] = cancellation_event
            try:
                future = executor.submit(
                    transcribe_attributed_chunks_job,
                    turns,
                    self.model_size,
                    self.device,
                    self.compute_type,
                    self.device_index,
                    job_id,
                    dialog_id,
                    label,
                    duration_seconds,
                    core_seconds,
                    context_seconds,
                    self._event_queue,
                    self.model_path,
                    cancellation_event,
                )
            except BaseException:
                if (
                    self._chunk_cancellation_events.get(job_id)
                    is cancellation_event
                ):
                    self._chunk_cancellation_events.pop(job_id, None)
                try:
                    cancellation_event.set()
                except Exception:
                    pass
                raise
            def forget_event(_done: object) -> None:
                self._forget_chunk_cancellation_event(
                    job_id,
                    cancellation_event,
                )

            future.add_done_callback(forget_event)
        return future

    def _new_parakeet_cancellation_event(self, job_id: str) -> Any:
        with self._lifecycle_lock:
            if self._event_manager is not None:
                cancellation_event = self._event_manager.Event()
            else:
                cancellation_event = threading.Event()
            self._parakeet_cancellation_events.setdefault(job_id, []).append(
                cancellation_event
            )
            return cancellation_event

    def _track_parakeet_future(
        self,
        job_id: str,
        cancellation_event: Any,
        future: concurrent.futures.Future[Any],
    ) -> None:
        future.add_done_callback(
            lambda _done: self._forget_parakeet_cancellation_event(
                job_id, cancellation_event
            )
        )

    def _forget_parakeet_cancellation_event(
        self,
        job_id: str,
        cancellation_event: Any,
    ) -> None:
        with self._lifecycle_lock:
            events = self._parakeet_cancellation_events.get(job_id)
            if not events:
                return
            self._parakeet_cancellation_events[job_id] = [
                event for event in events if event is not cancellation_event
            ]
            if not self._parakeet_cancellation_events[job_id]:
                self._parakeet_cancellation_events.pop(job_id, None)

    def cancel_parakeet_job(self, job_id: str) -> bool:
        """Cooperatively terminate every active NeMo-Speech process for a job."""

        with self._lifecycle_lock:
            events = tuple(self._parakeet_cancellation_events.get(job_id, ()))
        requested = False
        for cancellation_event in events:
            try:
                cancellation_event.set()
                requested = True
            except Exception:
                pass
        return requested

    def _forget_chunk_cancellation_event(
        self,
        job_id: str,
        cancellation_event: Any,
    ) -> None:
        with self._lifecycle_lock:
            if (
                self._chunk_cancellation_events.get(job_id)
                is cancellation_event
            ):
                self._chunk_cancellation_events.pop(job_id, None)

    def cancel_attributed_chunks(self, job_id: str) -> bool:
        """Request cooperative cancellation after the current decode window."""

        with self._lifecycle_lock:
            cancellation_event = self._chunk_cancellation_events.get(job_id)
            if cancellation_event is None:
                return False
            try:
                cancellation_event.set()
            except Exception:
                if (
                    self._chunk_cancellation_events.get(job_id)
                    is cancellation_event
                ):
                    self._chunk_cancellation_events.pop(job_id, None)
                return False
            return True

    def submit_timed_media_decode(
        self,
        audio_path: str,
        duration_seconds: float,
        job_id: str | None = None,
    ) -> concurrent.futures.Future[TimedWordTranscript]:
        """Decode one file for later attribution to one or more timelines."""

        self.start()
        if self._executor is None:
            raise RuntimeError("Transcription executor did not start.")
        tracking_id = job_id or f"timed-{time.monotonic_ns()}"
        cancellation_event = (
            self._new_parakeet_cancellation_event(tracking_id)
            if _is_parakeet_model(self.model_size)
            else None
        )
        try:
            future = self._executor.submit(
                decode_timed_media_job,
                audio_path,
                self.model_size,
                self.device,
                self.compute_type,
                self.device_index,
                duration_seconds,
                self.model_path,
                cancellation_event,
            )
        except BaseException:
            if cancellation_event is not None:
                self._forget_parakeet_cancellation_event(
                    tracking_id, cancellation_event
                )
            raise
        if cancellation_event is not None:
            self._track_parakeet_future(
                tracking_id, cancellation_event, future
            )
        return future

    def submit_chunked_timed_media_decode(
        self,
        audio_path: str,
        duration_seconds: float,
        *,
        core_seconds: float = DEFAULT_TIMED_MEDIA_CORE_SECONDS,
        context_seconds: float = DEFAULT_TIMED_MEDIA_CONTEXT_SECONDS,
        job_id: str | None = None,
    ) -> concurrent.futures.Future[TimedWordTranscript]:
        """Decode a long file into one reusable speaker-neutral transcript."""

        self.start()
        if self._executor is None:
            raise RuntimeError("Transcription executor did not start.")
        tracking_id = job_id or f"timed-chunks-{time.monotonic_ns()}"
        cancellation_event = (
            self._new_parakeet_cancellation_event(tracking_id)
            if _is_parakeet_model(self.model_size)
            else None
        )
        try:
            future = self._executor.submit(
                decode_chunked_timed_media_job,
                audio_path,
                self.model_size,
                self.device,
                self.compute_type,
                self.device_index,
                duration_seconds,
                core_seconds,
                context_seconds,
                self.model_path,
                cancellation_event,
            )
        except BaseException:
            if cancellation_event is not None:
                self._forget_parakeet_cancellation_event(
                    tracking_id, cancellation_event
                )
            raise
        if cancellation_event is not None:
            self._track_parakeet_future(
                tracking_id, cancellation_event, future
            )
        return future

    def submit_model_preload(
        self,
        model_path: str | None = None,
    ) -> concurrent.futures.Future[WhisperRuntime]:
        if model_path:
            self.model_path = model_path
        self.start()
        if self._executor is None:
            raise RuntimeError("Transcription executor did not start.")
        if self._transcribe_fn is transcribe_batch:
            return self._executor.submit(
                preload_model_job,
                self.model_size,
                self.device,
                self.compute_type,
                self.device_index,
                self._event_queue,
                self.download_route,
                self.download_profile,
                self.model_path,
            )
        return self._executor.submit(
            lambda: self.runtime,
        )

    def drain_events(self) -> list[object]:
        if self._event_queue is None:
            return []
        events: list[object] = []
        while True:
            try:
                events.append(self._event_queue.get_nowait())
            except queue.Empty:
                break
            except Exception:
                break
        return events

    def stop(self, wait: bool = True, force: bool = False) -> None:
        with self._lifecycle_lock:
            executor = self._executor
            if executor is None:
                return
            event_manager = self._event_manager
            deferred_processes = (
                _executor_process_snapshot(executor)
                if event_manager is not None and not wait and not force
                else ()
            )
            cancellation_events = tuple(
                self._chunk_cancellation_events.values()
            ) + tuple(
                event
                for events in self._parakeet_cancellation_events.values()
                for event in events
            )
            self._chunk_cancellation_events.clear()
            self._parakeet_cancellation_events.clear()
            self._executor = None
            self._event_manager = None
            self._event_queue = None

        for cancellation_event in cancellation_events:
            try:
                cancellation_event.set()
            except Exception:
                pass
        _shutdown_executor(executor, wait=wait, force=force)
        if event_manager is not None:
            if deferred_processes:
                _defer_event_manager_shutdown(
                    event_manager,
                    deferred_processes,
                )
            else:
                event_manager.shutdown()

    def __enter__(self) -> "TranscriptionService":
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()
