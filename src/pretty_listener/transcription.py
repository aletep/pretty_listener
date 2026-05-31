from __future__ import annotations

import concurrent.futures
import multiprocessing
import tempfile
import time
import wave
from pathlib import Path
from typing import Callable

from .config import (
    DEFAULT_COMPUTE_TYPE,
    DEFAULT_DEVICE,
    DEFAULT_MODEL_SIZE,
    SAMPLE_WIDTH_BYTES,
    TRANSCRIPTION_WORKERS,
)
from .models import AudioBatch, TranscriptionResult

_MODEL = None
_MODEL_KEY: tuple[str, str, str] | None = None


def _load_model(model_size: str, device: str, compute_type: str):
    global _MODEL, _MODEL_KEY
    key = (model_size, device, compute_type)
    if _MODEL is None or _MODEL_KEY != key:
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise RuntimeError(
                "Missing dependency 'faster-whisper'. Install the project dependencies first."
            ) from exc
        _MODEL = WhisperModel(model_size, device=device, compute_type=compute_type)
        _MODEL_KEY = key
    return _MODEL


def _write_temp_wav(batch: AudioBatch) -> Path:
    temp = tempfile.NamedTemporaryFile(
        prefix="pretty-listener-", suffix=".wav", delete=False
    )
    path = Path(temp.name)
    temp.close()
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(SAMPLE_WIDTH_BYTES)
        wav_file.setframerate(batch.sample_rate)
        wav_file.writeframes(batch.pcm_bytes)
    return path


def transcribe_batch(
    batch: AudioBatch,
    model_size: str = DEFAULT_MODEL_SIZE,
    device: str = DEFAULT_DEVICE,
    compute_type: str = DEFAULT_COMPUTE_TYPE,
) -> TranscriptionResult:
    wav_path = _write_temp_wav(batch)
    try:
        model = _load_model(model_size, device, compute_type)
        segments, info = model.transcribe(str(wav_path), language=None, vad_filter=True)
        text = " ".join(segment.text.strip() for segment in segments).strip()
        return TranscriptionResult(
            source=batch.source,
            device_name=batch.device_name,
            started_at=batch.started_at,
            ended_at=batch.ended_at,
            recognized_at=time.time(),
            language=getattr(info, "language", None),
            language_probability=getattr(info, "language_probability", None),
            text=text,
        )
    finally:
        wav_path.unlink(missing_ok=True)


TranscribeCallable = Callable[[AudioBatch, str, str, str], TranscriptionResult]


class TranscriptionService:
    def __init__(
        self,
        model_size: str = DEFAULT_MODEL_SIZE,
        device: str = DEFAULT_DEVICE,
        compute_type: str = DEFAULT_COMPUTE_TYPE,
        max_workers: int = TRANSCRIPTION_WORKERS,
        transcribe_fn: TranscribeCallable = transcribe_batch,
    ) -> None:
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type
        self.max_workers = max_workers
        self._transcribe_fn = transcribe_fn
        self._executor: concurrent.futures.Executor | None = None

    def start(self) -> None:
        if self._executor is not None:
            return
        if self._transcribe_fn is transcribe_batch:
            context = multiprocessing.get_context("spawn")
            self._executor = concurrent.futures.ProcessPoolExecutor(
                max_workers=self.max_workers,
                mp_context=context,
            )
        else:
            self._executor = concurrent.futures.ThreadPoolExecutor(
                max_workers=self.max_workers
            )

    def submit(self, batch: AudioBatch) -> concurrent.futures.Future[TranscriptionResult]:
        self.start()
        if self._executor is None:
            raise RuntimeError("Transcription executor did not start.")
        return self._executor.submit(
            self._transcribe_fn,
            batch,
            self.model_size,
            self.device,
            self.compute_type,
        )

    def stop(self, wait: bool = True) -> None:
        if self._executor is None:
            return
        self._executor.shutdown(wait=wait, cancel_futures=True)
        self._executor = None

    def __enter__(self) -> "TranscriptionService":
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()
