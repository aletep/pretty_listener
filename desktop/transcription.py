from __future__ import annotations

import concurrent.futures
import multiprocessing
import os
import queue
import subprocess
import tempfile
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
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
_MODEL_FALLBACKS: dict[
    tuple[str, str, str, int],
    tuple[str, str, str, int],
] = {}

CUDA_MODEL_MEMORY_MB = {
    "tiny": 900,
    "base": 1_400,
    "small": 2_800,
    "medium": 5_600,
    "turbo": 7_000,
    "large": 9_500,
}
CUDA_MEMORY_RESERVE_MB = 1_024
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


@dataclass(frozen=True)
class WhisperRuntime:
    device: str = DEFAULT_DEVICE
    compute_type: str = DEFAULT_COMPUTE_TYPE
    device_index: int = 0
    label: str = "CPU · int8"
    reason: str = "CPU fallback"


@dataclass(frozen=True)
class CudaDeviceInfo:
    index: int
    name: str
    memory_total_mb: int | None


@dataclass(frozen=True)
class WhisperDeviceChoice:
    id: str
    label: str
    enabled: bool = True
    device_mode: str = "auto"
    device_index: int | None = None
    reason: str = ""


def resolve_whisper_runtime(
    model_size: str = DEFAULT_MODEL_SIZE,
    device_preference: str = "auto",
    device_index: int | None = None,
) -> WhisperRuntime:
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
    cuda_count = _cuda_device_count()
    cuda_devices = _query_cuda_devices()
    if not cuda_devices and cuda_count > 0:
        cuda_devices = [
            CudaDeviceInfo(index, f"CUDA GPU {index}", None)
            for index in range(cuda_count)
        ]
    for device in cuda_devices:
        memory = (
            ""
            if device.memory_total_mb is None
            else f" · {device.memory_total_mb // 1024} GB VRAM"
        )
        choices.append(
            WhisperDeviceChoice(
                id=f"cuda:{device.index}",
                label=f"CUDA {device.index}: {device.name}{memory}",
                enabled=True,
                device_mode="cuda",
                device_index=device.index,
                reason="CTranslate2 CUDA backend",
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


def _resolve_cuda_runtime(
    model_size: str,
    device_index: int | None,
    forced: bool,
) -> WhisperRuntime:
    logger = get_logger()
    cuda_count = _cuda_device_count()
    if cuda_count <= 0:
        unsupported = _unsupported_gpu_summary()
        reason = "CUDA GPU is not available"
        if unsupported:
            reason = f"{reason}; unsupported GPU detected: {unsupported}"
        if forced:
            reason = f"Selected CUDA device is not available; {reason}"
        return WhisperRuntime(reason=reason)

    devices = _query_cuda_devices()
    selected: CudaDeviceInfo | None = None
    if forced and device_index is not None:
        selected = next((item for item in devices if item.index == device_index), None)
        if selected is None and 0 <= device_index < cuda_count:
            selected = CudaDeviceInfo(device_index, f"CUDA GPU {device_index}", None)
        if selected is None:
            return WhisperRuntime(
                reason=f"Selected CUDA device {device_index} is not available; using CPU"
            )
    elif devices:
        selected = max(
            devices,
            key=lambda item: item.memory_total_mb if item.memory_total_mb is not None else -1,
        )
    else:
        selected = CudaDeviceInfo(0, "CUDA GPU 0", None)

    if selected is None:
        return WhisperRuntime(reason="CUDA device could not be selected; using CPU")

    if devices and not forced:
        device = max(
            devices,
            key=lambda item: item.memory_total_mb if item.memory_total_mb is not None else -1,
        )
    else:
        device = selected

    required_mb = _cuda_memory_required_mb(model_size)
    if (
        device.memory_total_mb is not None
        and device.memory_total_mb < required_mb
    ):
        return WhisperRuntime(
            reason=(
                f"CUDA device {device.index} has {device.memory_total_mb} MB VRAM, "
                f"needs about {required_mb} MB for {model_size}"
            )
        )

    compute_type = _cuda_compute_type()
    if compute_type is None:
        return WhisperRuntime(reason="CUDA compute types are not supported by CTranslate2")

    runtime = WhisperRuntime(
        device="cuda",
        compute_type=compute_type,
        device_index=device.index,
        label=f"CUDA: {device.name} · {compute_type}",
        reason=(
            f"selected CUDA device {device.index}"
            if device.memory_total_mb is None
            else f"selected CUDA device {device.index} with {device.memory_total_mb} MB VRAM"
        ),
    )
    logger.info("resolved whisper runtime model=%s runtime=%s", model_size, runtime)
    return runtime


def _cuda_device_count() -> int:
    try:
        import ctranslate2
    except Exception:
        return 0
    try:
        return max(0, int(ctranslate2.get_cuda_device_count()))
    except Exception:
        return 0


def _cuda_compute_type() -> str | None:
    try:
        import ctranslate2
    except Exception:
        return None
    try:
        supported = set(ctranslate2.get_supported_compute_types("cuda"))
    except Exception:
        return None
    for compute_type in ("float16", "int8_float16", "int8"):
        if compute_type in supported:
            return compute_type
    return None


def _query_cuda_devices() -> list[CudaDeviceInfo]:
    command = [
        "nvidia-smi",
        "--query-gpu=index,name,memory.total",
        "--format=csv,noheader,nounits",
    ]
    try:
        completed = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
    except OSError:
        return []
    if completed.returncode != 0:
        return []
    devices: list[CudaDeviceInfo] = []
    for line in completed.stdout.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 3:
            continue
        try:
            index = int(parts[0])
        except ValueError:
            continue
        try:
            memory_total_mb: int | None = int(parts[2])
        except ValueError:
            memory_total_mb = None
        devices.append(CudaDeviceInfo(index, parts[1] or f"CUDA GPU {index}", memory_total_mb))
    return devices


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
        )
    except OSError:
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
    _prepare_network_environment()
    global _MODEL, _MODEL_KEY
    requested_key = (model_size, device, compute_type, device_index)
    key = _MODEL_FALLBACKS.get(requested_key, requested_key)
    if _MODEL is None or _MODEL_KEY != key:
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise RuntimeError(
                "Missing dependency 'faster-whisper'. Install the project dependencies first."
            ) from exc
        try:
            _MODEL = WhisperModel(
                model_path or key[0],
                device=key[1],
                compute_type=key[2],
                device_index=key[3],
            )
            _MODEL_KEY = key
        except Exception:
            if key[1] == "cpu":
                raise
            logger = get_logger()
            fallback_key = (model_size, DEFAULT_DEVICE, DEFAULT_COMPUTE_TYPE, 0)
            logger.exception(
                "failed to load whisper runtime model=%s device=%s compute_type=%s device_index=%s; falling back to CPU",
                model_size,
                device,
                compute_type,
                device_index,
            )
            _MODEL = WhisperModel(
                model_path or fallback_key[0],
                device=fallback_key[1],
                compute_type=fallback_key[2],
                device_index=fallback_key[3],
            )
            _MODEL_KEY = fallback_key
            _MODEL_FALLBACKS[requested_key] = fallback_key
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
    if len(turns) > 1:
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
        and (turn.speaker_voiceprint or turn.clustering_voiceprint)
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
        try:
            segments, info = model.transcribe(
                str(wav_path),
                language=None,
                vad_filter=False,
                condition_on_previous_text=False,
            )
        except TypeError as exc:
            if "condition_on_previous_text" not in str(exc):
                raise
            segments, info = model.transcribe(
                str(wav_path),
                language=None,
                vad_filter=False,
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
        self.max_workers = max_workers or transcription_worker_count(
            model_size,
            self.runtime,
        )
        self._transcribe_fn = transcribe_fn
        self.download_route = download_route
        self.download_profile = download_profile
        self.model_path = model_path
        self._executor: concurrent.futures.Executor | None = None
        self._event_manager = None
        self._event_queue = None

    def start(self) -> None:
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
            return self._executor.submit(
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
            )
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
        return self._executor.submit(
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
        )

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
        if self._executor is None:
            return
        _shutdown_executor(self._executor, wait=wait, force=force)
        self._executor = None
        if self._event_manager is not None:
            self._event_manager.shutdown()
            self._event_manager = None
        self._event_queue = None

    def __enter__(self) -> "TranscriptionService":
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()
