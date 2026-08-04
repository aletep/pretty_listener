from __future__ import annotations

import concurrent.futures
import multiprocessing
import queue
import subprocess
import tempfile
import time
import wave
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Iterable

from .config import (
    DEFAULT_COMPUTE_TYPE,
    DEFAULT_DEVICE,
    DEFAULT_MODEL_SIZE,
    SAMPLE_RATE,
    SAMPLE_WIDTH_BYTES,
)
from .diagnostics import get_logger
from .models import (
    ProcessingProgress,
    SpeakerAssignmentPlan,
    SpeakerTurn,
    TranscribedTurnResult,
    TranscriptionResult,
)
from .speaker_turns import SpeakerTurnAnalyzer, SpeakerTurnCoalescer
from .runtime import bundled_tool_path
from .transcription import (
    WhisperRuntime,
    _analysis_percent,
    _put_event,
    _shutdown_executor,
    _transcribe_turns,
    turns_to_assignment_results,
)
from .voiceprint import extract_voiceprint

SUPPORTED_MEDIA_EXTENSIONS = {
    ".aac",
    ".aiff",
    ".avi",
    ".flac",
    ".m4a",
    ".mka",
    ".mkv",
    ".mov",
    ".mp3",
    ".mp4",
    ".oga",
    ".ogg",
    ".opus",
    ".wav",
    ".webm",
    ".wma",
}


@dataclass(frozen=True)
class MediaFileTranscription:
    media_path: str
    relative_path: str
    duration_seconds: float
    results: list[TranscriptionResult]
    warnings: list[str]
    job_id: str | None = None


@dataclass(frozen=True)
class MediaFileAnalysis:
    media_path: str
    relative_path: str
    duration_seconds: float
    turns: list[SpeakerTurn]
    warnings: list[str]
    job_id: str | None = None
    temporary_audio_path: str | None = None


def missing_media_tools() -> list[str]:
    return [tool for tool in ("ffmpeg", "ffprobe") if bundled_tool_path(tool) is None]


def is_supported_media_file(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in SUPPORTED_MEDIA_EXTENSIONS


def discover_media_files(path: Path) -> list[Path]:
    if path.is_file():
        return [path] if is_supported_media_file(path) else []
    if not path.is_dir():
        return []
    files = [candidate for candidate in path.rglob("*") if is_supported_media_file(candidate)]
    return sorted(files, key=lambda candidate: candidate.relative_to(path).as_posix().lower())


def media_filter() -> str:
    extensions = " ".join(f"*{extension}" for extension in sorted(SUPPORTED_MEDIA_EXTENSIONS))
    return f"Media files ({extensions});;All files (*)"


def build_extract_audio_command(media_path: Path, wav_path: Path) -> list[str]:
    ffmpeg = bundled_tool_path("ffmpeg")
    return [
        str(ffmpeg) if ffmpeg is not None else "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(media_path),
        "-map",
        "0:a:0",
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(SAMPLE_RATE),
        "-sample_fmt",
        "s16",
        str(wav_path),
    ]


def probe_media_duration_seconds(
    media_path: Path,
    run_fn: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> float | None:
    ffprobe = bundled_tool_path("ffprobe")
    command = [
        str(ffprobe) if ffprobe is not None else "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(media_path),
    ]
    completed = run_fn(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        return None
    try:
        duration = float((completed.stdout or "").strip())
    except ValueError:
        return None
    return duration if duration > 0 else None


def extract_audio_to_temp_wav(
    media_path: Path,
    run_fn: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> Path:
    temp = tempfile.NamedTemporaryFile(
        prefix="pretty-listener-import-", suffix=".wav", delete=False
    )
    wav_path = Path(temp.name)
    temp.close()
    command = build_extract_audio_command(media_path, wav_path)
    try:
        completed = run_fn(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
    except Exception:
        wav_path.unlink(missing_ok=True)
        raise
    if completed.returncode != 0:
        wav_path.unlink(missing_ok=True)
        message = (completed.stderr or completed.stdout or "unknown ffmpeg error").strip()
        raise RuntimeError(message)
    return wav_path


def analyze_media_file(
    media_path: str,
    relative_path: str,
    timeline_started_at: float,
    timeline_offset_seconds: float,
    job_id: str | None = None,
    dialog_id: int | None = None,
    file_index: int | None = None,
    event_queue: Any | None = None,
) -> MediaFileAnalysis:
    logger = get_logger()
    path = Path(media_path)
    wav_path: Path | None = None
    keep_wav = False
    warnings: list[str] = []
    label = relative_path
    logger.info("media analysis started job_id=%s file=%s", job_id, relative_path)
    try:
        _emit_media_progress(
            event_queue,
            job_id,
            "extracting",
            0,
            1,
            0,
            label,
            None,
        )
        wav_path = extract_audio_to_temp_wav(path)
        _emit_media_progress(
            event_queue,
            job_id,
            "extracting",
            1,
            1,
            10,
            label,
            None,
        )
        pcm_bytes, duration_seconds = read_wav_pcm(wav_path)

        def progress_callback(
            stage: str, completed: int, total: int | None, detail: str | None
        ) -> None:
            percent = _analysis_percent(stage, completed, total, has_extract=True)
            _emit_media_progress(
                event_queue,
                job_id,
                stage,
                completed,
                total,
                percent,
                label,
                detail,
            )

        turns = SpeakerTurnAnalyzer().analyze(
            pcm_bytes=pcm_bytes,
            sample_rate=SAMPLE_RATE,
            source="remote",
            started_at=timeline_started_at + timeline_offset_seconds,
            device_name=f"media:{relative_path}",
            progress_callback=progress_callback,
        )
        timeline_origin = timeline_started_at + timeline_offset_seconds
        referenced_turns = [
            replace(
                turn,
                pcm_bytes=b"",
                audio_path=str(wav_path),
                audio_start_seconds=max(0.0, turn.started_at - timeline_origin),
                audio_end_seconds=max(0.0, turn.ended_at - timeline_origin),
            )
            for turn in turns
        ]
        if job_id is not None and dialog_id is not None:
            cluster_results = turns_to_assignment_results(referenced_turns)
            if cluster_results:
                _put_event(
                    event_queue,
                    SpeakerAssignmentPlan(
                        job_id=job_id,
                        dialog_id=dialog_id,
                        kind="media_import",
                        cluster_results=cluster_results,
                    ),
                )
        _emit_media_progress(
            event_queue,
            job_id,
            "turn_cutting",
            len(referenced_turns),
            len(referenced_turns),
            45,
            label,
            f"{len(referenced_turns)} turns",
        )
        keep_wav = bool(referenced_turns)
        return MediaFileAnalysis(
            media_path=str(path),
            relative_path=relative_path,
            duration_seconds=duration_seconds,
            turns=referenced_turns,
            warnings=warnings,
            job_id=job_id,
            temporary_audio_path=str(wav_path) if keep_wav else None,
        )
    except RuntimeError as exc:
        logger.exception("media analysis failed job_id=%s file=%s", job_id, relative_path)
        warnings.append(f"{relative_path}: {exc}")
        _emit_media_progress(
            event_queue,
            job_id,
            "failed",
            1,
            1,
            100,
            label,
            str(exc),
        )
        return MediaFileAnalysis(
            media_path=str(path),
            relative_path=relative_path,
            duration_seconds=0.0,
            turns=[],
            warnings=warnings,
            job_id=job_id,
        )
    finally:
        if wav_path is not None and not keep_wav:
            wav_path.unlink(missing_ok=True)


def transcribe_media_file(
    media_path: str,
    relative_path: str,
    timeline_started_at: float,
    timeline_offset_seconds: float,
    model_size: str = DEFAULT_MODEL_SIZE,
    device: str = DEFAULT_DEVICE,
    compute_type: str = DEFAULT_COMPUTE_TYPE,
    device_index: int = 0,
    job_id: str | None = None,
    dialog_id: int | None = None,
    file_index: int | None = None,
    event_queue: Any | None = None,
) -> MediaFileTranscription:
    logger = get_logger()
    path = Path(media_path)
    wav_path: Path | None = None
    warnings: list[str] = []
    label = relative_path
    logger.info("media transcription started job_id=%s file=%s", job_id, relative_path)
    try:
        _emit_media_progress(
            event_queue,
            job_id,
            "extracting",
            0,
            1,
            0,
            label,
            None,
        )
        wav_path = extract_audio_to_temp_wav(path)
        _emit_media_progress(
            event_queue,
            job_id,
            "extracting",
            1,
            1,
            10,
            label,
            None,
        )
        pcm_bytes, duration_seconds = read_wav_pcm(wav_path)

        def progress_callback(
            stage: str, completed: int, total: int | None, detail: str | None
        ) -> None:
            percent = _analysis_percent(stage, completed, total, has_extract=True)
            _emit_media_progress(
                event_queue,
                job_id,
                stage,
                completed,
                total,
                percent,
                label,
                detail,
            )

        turns = SpeakerTurnAnalyzer().analyze(
            pcm_bytes=pcm_bytes,
            sample_rate=SAMPLE_RATE,
            source="remote",
            started_at=timeline_started_at + timeline_offset_seconds,
            device_name=f"media:{relative_path}",
            progress_callback=progress_callback,
        )
        turns = SpeakerTurnCoalescer().coalesce(turns)
        if job_id is not None and dialog_id is not None:
            cluster_results = turns_to_assignment_results(turns)
            if cluster_results:
                _put_event(
                    event_queue,
                    SpeakerAssignmentPlan(
                        job_id=job_id,
                        dialog_id=dialog_id,
                        kind="media_import",
                        cluster_results=cluster_results,
                    ),
                )

        total_turns = len(turns)
        results = _transcribe_turns(
            turns,
            model_size=model_size,
            device=device,
            compute_type=compute_type,
            device_index=device_index,
            event_queue=event_queue,
            job_id=job_id,
            dialog_id=dialog_id,
            kind="media_import",
            label=label,
            file_index=file_index,
        )
        _emit_media_progress(
            event_queue,
            job_id,
            "done",
            total_turns,
            total_turns,
            100,
            label,
            None,
        )
        return MediaFileTranscription(
            media_path=str(path),
            relative_path=relative_path,
            duration_seconds=duration_seconds,
            results=results,
            warnings=warnings,
            job_id=job_id,
        )
    except RuntimeError as exc:
        logger.exception("media transcription failed job_id=%s file=%s", job_id, relative_path)
        warnings.append(f"{relative_path}: {exc}")
        _emit_media_progress(
            event_queue,
            job_id,
            "failed",
            1,
            1,
            100,
            label,
            str(exc),
        )
        return MediaFileTranscription(
            media_path=str(path),
            relative_path=relative_path,
            duration_seconds=0.0,
            results=[],
            warnings=warnings,
            job_id=job_id,
        )
    finally:
        if wav_path is not None:
            wav_path.unlink(missing_ok=True)


def read_wav_pcm(wav_path: Path) -> tuple[bytes, float]:
    with wave.open(str(wav_path), "rb") as wav_file:
        channels = wav_file.getnchannels()
        sample_width = wav_file.getsampwidth()
        sample_rate = wav_file.getframerate()
        frame_count = wav_file.getnframes()
        pcm_bytes = wav_file.readframes(frame_count)
    if channels != 1 or sample_width != SAMPLE_WIDTH_BYTES or sample_rate != SAMPLE_RATE:
        raise RuntimeError("Extracted audio has an unexpected WAV format.")
    return pcm_bytes, frame_count / sample_rate if sample_rate else 0.0


def _segments_to_results(
    segments: Iterable[object],
    info: object,
    pcm_bytes: bytes,
    duration_seconds: float,
    relative_path: str,
    timeline_started_at: float,
    timeline_offset_seconds: float,
) -> list[TranscriptionResult]:
    results: list[TranscriptionResult] = []
    for segment in segments:
        text = str(getattr(segment, "text", "")).strip()
        if not text:
            continue
        segment_start = max(0.0, float(getattr(segment, "start", 0.0)))
        segment_end = max(segment_start, float(getattr(segment, "end", segment_start)))
        segment_end = min(segment_end, duration_seconds) if duration_seconds > 0 else segment_end
        started_at = timeline_started_at + timeline_offset_seconds + segment_start
        ended_at = timeline_started_at + timeline_offset_seconds + segment_end
        segment_pcm = slice_pcm(pcm_bytes, segment_start, segment_end)
        voiceprint = extract_voiceprint(
            segment_pcm,
            SAMPLE_RATE,
            SAMPLE_WIDTH_BYTES,
        )
        results.append(
            TranscriptionResult(
                source="remote",
                started_at=started_at,
                ended_at=ended_at,
                recognized_at=time.time(),
                language=getattr(info, "language", None),
                language_probability=getattr(info, "language_probability", None),
                text=text,
                device_name=f"media:{relative_path}",
                speaker_voiceprint=voiceprint,
                voiceprint_quality={
                    "duration_ms": round((segment_end - segment_start) * 1000),
                    "has_voiceprint": voiceprint is not None,
                },
            )
        )
    return results


def slice_pcm(pcm_bytes: bytes, start_seconds: float, end_seconds: float) -> bytes:
    sample_start = max(0, int(round(start_seconds * SAMPLE_RATE)))
    sample_end = max(sample_start, int(round(end_seconds * SAMPLE_RATE)))
    byte_start = sample_start * SAMPLE_WIDTH_BYTES
    byte_end = sample_end * SAMPLE_WIDTH_BYTES
    return pcm_bytes[byte_start:byte_end]


def _emit_media_progress(
    event_queue: Any | None,
    job_id: str | None,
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
            kind="media_import",
            stage=stage,  # type: ignore[arg-type]
            completed_units=completed_units,
            total_units=total_units,
            percent=percent,
            label=label,
            detail=detail,
            updated_at=time.time(),
        ),
    )


MediaImportCallable = Callable[..., MediaFileTranscription]


class MediaImportService:
    def __init__(
        self,
        model_size: str = DEFAULT_MODEL_SIZE,
        device: str = DEFAULT_DEVICE,
        compute_type: str = DEFAULT_COMPUTE_TYPE,
        device_index: int = 0,
        runtime: WhisperRuntime | None = None,
        import_fn: MediaImportCallable = transcribe_media_file,
    ) -> None:
        if runtime is not None:
            device = runtime.device
            compute_type = runtime.compute_type
            device_index = runtime.device_index
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type
        self.device_index = device_index
        self.runtime = runtime
        self._import_fn = import_fn
        self._executor: concurrent.futures.Executor | None = None
        self._event_manager = None
        self._event_queue = None

    def start(self) -> None:
        if self._executor is not None:
            return
        if self._import_fn is transcribe_media_file:
            context = multiprocessing.get_context("spawn")
            self._event_manager = context.Manager()
            self._event_queue = self._event_manager.Queue()
            self._executor = concurrent.futures.ProcessPoolExecutor(
                max_workers=1,
                mp_context=context,
            )
        else:
            self._event_queue = queue.Queue()
            self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)

    def submit(
        self,
        media_path: Path,
        relative_path: Path,
        timeline_started_at: float,
        timeline_offset_seconds: float,
        dialog_id: int | None = None,
        job_id: str | None = None,
        file_index: int | None = None,
    ) -> concurrent.futures.Future[MediaFileTranscription]:
        self.start()
        if self._executor is None:
            raise RuntimeError("Media import executor did not start.")
        if self._import_fn is transcribe_media_file:
            return self._executor.submit(
                self._import_fn,
                str(media_path),
                relative_path.as_posix(),
                timeline_started_at,
                timeline_offset_seconds,
                self.model_size,
                self.device,
                self.compute_type,
                self.device_index,
                job_id,
                dialog_id,
                file_index,
                self._event_queue,
            )
        return self._executor.submit(
            self._import_fn,
            str(media_path),
            relative_path.as_posix(),
            timeline_started_at,
            timeline_offset_seconds,
            self.model_size,
            self.device,
            self.compute_type,
        )

    def submit_analysis(
        self,
        media_path: Path,
        relative_path: Path,
        timeline_started_at: float,
        timeline_offset_seconds: float,
        dialog_id: int | None = None,
        job_id: str | None = None,
        file_index: int | None = None,
    ) -> concurrent.futures.Future[MediaFileAnalysis]:
        self.start()
        if self._executor is None:
            raise RuntimeError("Media import executor did not start.")
        return self._executor.submit(
            analyze_media_file,
            str(media_path),
            relative_path.as_posix(),
            timeline_started_at,
            timeline_offset_seconds,
            job_id,
            dialog_id,
            file_index,
            self._event_queue,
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

    def __enter__(self) -> "MediaImportService":
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()
