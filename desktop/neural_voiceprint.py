from __future__ import annotations

import os
from pathlib import Path
import threading
import time

from .config import data_dir
from .diagnostics import get_logger

logger = get_logger()

WESPEAKER_REPO_ID = "Wespeaker/wespeaker-voxceleb-resnet34-LM"
WESPEAKER_FILENAME = "voxceleb_resnet34_LM.onnx"
WESPEAKER_EMBEDDING_MODEL = "wespeaker_voxceleb_resnet34_lm"
WESPEAKER_EMBEDDING_VERSION = "1"
MODEL_LOAD_RETRY_SECONDS = 30.0
INFERENCE_ERROR_LOG_INTERVAL_SECONDS = 30.0

_inference_error_lock = threading.Lock()
_last_inference_error_log_at = 0.0


class _SharedWeSpeakerSession:
    _lock = threading.Lock()
    _session = None
    _numpy = None
    _load_error: Exception | None = None
    _load_error_at: float | None = None

    @classmethod
    def session(cls):
        with cls._lock:
            if cls._session is not None and cls._numpy is not None:
                return cls._session, cls._numpy
            if (
                cls._load_error is not None
                and cls._load_error_at is not None
                and time.monotonic() - cls._load_error_at < MODEL_LOAD_RETRY_SECONDS
            ):
                raise cls._load_error
            cls._load_error = None
            cls._load_error_at = None
            try:
                import numpy as np
                import onnxruntime

                model_path = _resolve_model_path()
                options = onnxruntime.SessionOptions()
                options.inter_op_num_threads = 1
                options.intra_op_num_threads = 1
                options.enable_cpu_mem_arena = False
                options.log_severity_level = 4
                cls._session = onnxruntime.InferenceSession(
                    str(model_path),
                    providers=["CPUExecutionProvider"],
                    sess_options=options,
                )
                cls._numpy = np
                cls._load_error = None
                cls._load_error_at = None
                return cls._session, cls._numpy
            except Exception as exc:
                cls._load_error = exc
                cls._load_error_at = time.monotonic()
                logger.warning("WeSpeaker voiceprint unavailable: %s", exc)
                raise


def extract_neural_voiceprint(
    pcm_bytes: bytes,
    sample_rate: int,
    sample_width_bytes: int = 2,
) -> list[float] | None:
    return extract_neural_voiceprints(
        [pcm_bytes],
        sample_rate,
        sample_width_bytes,
    )[0]


def extract_neural_voiceprints(
    pcm_windows: list[bytes],
    sample_rate: int,
    sample_width_bytes: int = 2,
    batch_size: int = 32,
) -> list[list[float] | None]:
    results: list[list[float] | None] = [None] * len(pcm_windows)
    if not pcm_windows or sample_rate != 16_000 or sample_width_bytes != 2:
        return results
    try:
        session, np = _SharedWeSpeakerSession.session()
        grouped: dict[int, list[tuple[int, object]]] = {}
        for index, pcm_bytes in enumerate(pcm_windows):
            features = _compute_fbank(np, pcm_bytes, sample_rate)
            if features is not None:
                grouped.setdefault(int(features.shape[0]), []).append((index, features))
        input_name = session.get_inputs()[0].name
        output_name = session.get_outputs()[0].name
        for items in grouped.values():
            for start in range(0, len(items), max(1, batch_size)):
                chunk = items[start : start + max(1, batch_size)]
                feature_batch = np.stack([item[1] for item in chunk]).astype(
                    "float32",
                    copy=False,
                )
                embeddings = session.run(
                    [output_name],
                    {input_name: feature_batch},
                )[0]
                for (original_index, _), embedding in zip(chunk, embeddings):
                    vector = np.asarray(embedding, dtype="float32").reshape(-1)
                    norm = float(np.linalg.norm(vector))
                    if norm > 1e-8:
                        results[original_index] = [
                            round(float(value / norm), 7) for value in vector
                        ]
        return results
    except Exception as exc:
        _log_inference_error(exc)
        return results


def _log_inference_error(exc: Exception) -> None:
    global _last_inference_error_log_at
    now = time.monotonic()
    with _inference_error_lock:
        if now - _last_inference_error_log_at < INFERENCE_ERROR_LOG_INTERVAL_SECONDS:
            return
        _last_inference_error_log_at = now
    logger.warning("WeSpeaker inference failed: %s", exc, exc_info=True)


def _resolve_model_path() -> Path:
    configured = os.environ.get("PRETTY_LISTENER_SPEAKER_MODEL_PATH", "").strip()
    if configured:
        path = Path(configured).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"WeSpeaker ONNX model was not found: {path}")
        return path

    model_dir = data_dir() / "models" / "speaker" / "wespeaker-resnet34-lm"
    model_path = model_dir / WESPEAKER_FILENAME
    if model_path.is_file():
        return model_path

    from huggingface_hub import hf_hub_download
    from .model_download import normalize_proxy_environment

    model_dir.mkdir(parents=True, exist_ok=True)
    normalize_proxy_environment()
    os.environ.setdefault("HF_XET_HIGH_PERFORMANCE", "1")
    os.environ.setdefault("HF_XET_NUM_CONCURRENT_RANGE_GETS", "16")
    downloaded = hf_hub_download(
        repo_id=WESPEAKER_REPO_ID,
        filename=WESPEAKER_FILENAME,
        local_dir=model_dir,
    )
    return Path(downloaded)


def _compute_fbank(np, pcm_bytes: bytes, sample_rate: int):
    samples = np.frombuffer(pcm_bytes, dtype="<i2").astype("float32")
    frame_length = round(sample_rate * 0.025)
    frame_shift = round(sample_rate * 0.010)
    if samples.size < frame_length:
        return None
    frame_count = 1 + ((samples.size - frame_length) // frame_shift)
    if frame_count < 2:
        return None
    shape = (frame_count, frame_length)
    strides = (samples.strides[0] * frame_shift, samples.strides[0])
    frames = np.lib.stride_tricks.as_strided(
        samples,
        shape=shape,
        strides=strides,
    ).copy()
    frames -= np.mean(frames, axis=1, keepdims=True)
    frames[:, 1:] -= 0.97 * frames[:, :-1]
    frames *= np.hamming(frame_length).astype("float32")

    fft_size = 1 << (frame_length - 1).bit_length()
    power = np.abs(np.fft.rfft(frames, n=fft_size, axis=1)) ** 2
    mel_filters = _mel_filterbank(np, sample_rate, fft_size, 80)
    energies = np.maximum(power @ mel_filters.T, 1e-10)
    features = np.log(energies).astype("float32")
    features -= np.mean(features, axis=0, keepdims=True)
    return features


def _mel_filterbank(np, sample_rate: int, fft_size: int, bins: int):
    frequencies = np.linspace(0.0, sample_rate / 2.0, fft_size // 2 + 1)
    low_mel = _hz_to_mel(np, 20.0)
    high_mel = _hz_to_mel(np, sample_rate / 2.0)
    mel_points = np.linspace(low_mel, high_mel, bins + 2)
    hz_points = _mel_to_hz(np, mel_points)
    filters = np.zeros((bins, frequencies.size), dtype="float32")
    for index in range(bins):
        left, center, right = hz_points[index : index + 3]
        rising = (frequencies - left) / max(center - left, 1e-8)
        falling = (right - frequencies) / max(right - center, 1e-8)
        filters[index] = np.maximum(0.0, np.minimum(rising, falling))
    return filters


def _hz_to_mel(np, value):
    return 2595.0 * np.log10(1.0 + (value / 700.0))


def _mel_to_hz(np, value):
    return 700.0 * (np.power(10.0, value / 2595.0) - 1.0)
