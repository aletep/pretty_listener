from __future__ import annotations

import array
import concurrent.futures
import json
import math
import multiprocessing
import os
import queue
import subprocess
import sys
import tempfile
import time
import wave
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterable

from .config import (
    DEFAULT_COMPUTE_TYPE,
    DEFAULT_DEVICE,
    DEFAULT_MODEL_SIZE,
    SAMPLE_RATE,
    SAMPLE_WIDTH_BYTES,
)
from .community_diarization import (
    COMMUNITY_BACKEND,
    community_result_to_turns,
    diarize_with_community,
)
from .diagnostics import get_logger
from .models import (
    ProcessingProgress,
    SpeakerActivity,
    SpeakerAssignmentPlan,
    SpeakerTurn,
    TranscribedTurnResult,
    TranscriptionResult,
)
from .speaker_turns import (
    SpeakerTurnAnalyzer,
    SpeakerTurnCoalescer,
    find_media_speech_regions,
)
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
    speaker_activities: list[SpeakerActivity] = field(default_factory=list)
    diarization_backend: str = "legacy"
    diarization_model_revision: str | None = None


@dataclass(frozen=True)
class AudioStreamInfo:
    """One encoded audio stream inside a media container."""

    stream_index: int
    audio_ordinal: int
    codec_name: str | None
    channels: int
    channel_layout: str | None
    language: str | None = None
    title: str | None = None
    is_default: bool = False

    @property
    def display_label(self) -> str:
        parts = [f"Audio {self.audio_ordinal + 1}"]
        if self.title:
            parts.append(self.title)
        if self.language:
            parts.append(self.language)
        layout = self.channel_layout or (
            "mono" if self.channels == 1 else f"{self.channels} ch"
        )
        parts.append(layout)
        if self.codec_name:
            parts.append(self.codec_name)
        if self.is_default:
            parts.append("default")
        return " · ".join(parts)


@dataclass(frozen=True)
class AudioExtractionPlan:
    """A single mono source to extract and transcribe independently."""

    stream_index: int | None
    audio_ordinal: int = 0
    channel_index: int | None = None
    label: str = "Audio 1"
    reason: str = "primary_downmix"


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


def probe_media_audio_streams(
    media_path: Path,
    run_fn: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> list[AudioStreamInfo]:
    """Return audio streams without treating optional metadata as mandatory."""

    ffprobe = bundled_tool_path("ffprobe")
    command = [
        str(ffprobe) if ffprobe is not None else "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "a",
        "-show_entries",
        (
            "stream=index,codec_name,channels,channel_layout:"
            "stream_disposition=default:stream_tags=language,title"
        ),
        "-of",
        "json",
        str(media_path),
    ]
    try:
        completed = run_fn(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
    except Exception:
        return []
    if completed.returncode != 0:
        return []
    try:
        payload = json.loads(completed.stdout or "{}")
    except (TypeError, json.JSONDecodeError):
        return []
    raw_streams = payload.get("streams") if isinstance(payload, dict) else None
    if not isinstance(raw_streams, list):
        return []
    streams: list[AudioStreamInfo] = []
    for audio_ordinal, raw in enumerate(raw_streams):
        if not isinstance(raw, dict):
            continue
        try:
            stream_index = int(raw["index"])
            channels = int(raw.get("channels") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        if stream_index < 0 or channels <= 0:
            continue
        tags = raw.get("tags") if isinstance(raw.get("tags"), dict) else {}
        disposition = (
            raw.get("disposition")
            if isinstance(raw.get("disposition"), dict)
            else {}
        )
        default_value = disposition.get("default")
        is_default = default_value is True or str(default_value).strip() == "1"
        streams.append(
            AudioStreamInfo(
                stream_index=stream_index,
                audio_ordinal=audio_ordinal,
                codec_name=_optional_text(raw.get("codec_name")),
                channels=channels,
                channel_layout=_optional_text(raw.get("channel_layout")),
                language=_optional_text(tags.get("language")),
                title=_optional_text(tags.get("title")),
                is_default=is_default,
            )
        )
    return streams


def preferred_audio_stream(
    streams: Iterable[AudioStreamInfo],
) -> AudioStreamInfo | None:
    ordered = list(streams)
    if not ordered:
        return None
    return next((stream for stream in ordered if stream.is_default), ordered[0])


def plan_audio_extractions(
    streams: Iterable[AudioStreamInfo],
    *,
    stereo_probe_fn: Callable[[AudioStreamInfo], bool] | None = None,
    include_all_streams: bool = False,
    force_channel_split: bool = False,
) -> list[AudioExtractionPlan]:
    """Build conservative mono extraction plans.

    Alternate language/commentary streams are not selected automatically.  A
    stereo stream is split only after an explicit request or a caller-owned
    diagnostic probe.  The built-in UI deliberately requires confirmation:
    channel difference alone does not prove that the channels contain
    different speakers.
    """

    ordered = list(streams)
    if not ordered:
        return [AudioExtractionPlan(stream_index=None)]
    if include_all_streams:
        selected = ordered
    else:
        primary = preferred_audio_stream(ordered)
        selected = [primary] if primary is not None else []
    plans: list[AudioExtractionPlan] = []
    for stream in selected:
        split = stream.channels == 2 and (
            force_channel_split
            or bool(stereo_probe_fn and stereo_probe_fn(stream))
        )
        if split:
            for channel_index, channel_name in ((0, "L"), (1, "R")):
                plans.append(
                    AudioExtractionPlan(
                        stream_index=stream.stream_index,
                        audio_ordinal=stream.audio_ordinal,
                        channel_index=channel_index,
                        label=f"{stream.display_label} · {channel_name}",
                        reason="independent_stereo",
                    )
                )
            continue
        plans.append(
            AudioExtractionPlan(
                stream_index=stream.stream_index,
                audio_ordinal=stream.audio_ordinal,
                channel_index=None,
                label=stream.display_label,
                reason=(
                    "selected_stream"
                    if include_all_streams
                    else "primary_downmix"
                ),
            )
        )
    return plans or [AudioExtractionPlan(stream_index=None)]


def build_extract_audio_command(
    media_path: Path,
    wav_path: Path,
    *,
    stream_index: int | None = None,
    audio_ordinal: int = 0,
    channel_index: int | None = None,
) -> list[str]:
    if stream_index is not None and stream_index < 0:
        raise ValueError("stream_index must be non-negative")
    if audio_ordinal < 0:
        raise ValueError("audio_ordinal must be non-negative")
    if channel_index is not None and channel_index < 0:
        raise ValueError("channel_index must be non-negative")
    ffmpeg = bundled_tool_path("ffmpeg")
    command = [
        str(ffmpeg) if ffmpeg is not None else "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(media_path),
        "-map",
        f"0:{stream_index}" if stream_index is not None else f"0:a:{audio_ordinal}",
        "-vn",
    ]
    if channel_index is not None:
        command.extend(["-af", f"pan=mono|c0=c{channel_index}"])
    command.extend(
        [
        "-ac",
        "1",
        "-ar",
        str(SAMPLE_RATE),
        "-sample_fmt",
        "s16",
        str(wav_path),
        ]
    )
    return command


def probe_stereo_channel_independence(
    media_path: Path,
    stream: AudioStreamInfo,
    run_fn: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
    *,
    sample_seconds: float = 90.0,
    sample_rate: int = 8_000,
) -> bool:
    """Conservatively detect hard-panned speech in a stereo stream."""

    if stream.channels != 2:
        return False
    ffmpeg = bundled_tool_path("ffmpeg")
    command = [
        str(ffmpeg) if ffmpeg is not None else "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(media_path),
        "-map",
        f"0:{stream.stream_index}",
        "-vn",
        "-t",
        f"{max(1.0, float(sample_seconds)):.3f}",
        "-ac",
        "2",
        "-ar",
        str(sample_rate),
        "-f",
        "s16le",
        "pipe:1",
    ]
    try:
        completed = run_fn(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    except Exception:
        return False
    if completed.returncode != 0 or not completed.stdout:
        return False
    return analyze_channel_independence_from_pcm(
        completed.stdout,
        sample_rate=sample_rate,
    )


def analyze_channel_independence_from_pcm(
    stereo_pcm: bytes,
    *,
    sample_rate: int = 8_000,
) -> bool:
    """Return True only for strongly distinct, active left and right channels.

    The gate intentionally rejects ordinary stereo ambience: both channels
    need sustained speech-band energy dominance in different frames, while a
    gain-scaled copy remains highly correlated and is collapsed to mono.
    """

    if len(stereo_pcm) < 4 or len(stereo_pcm) % 4:
        return False
    samples = array.array("h")
    samples.frombytes(stereo_pcm)
    if sys.byteorder != "little":
        samples.byteswap()
    if len(samples) < max(2, sample_rate // 2) * 2:
        return False
    frame_samples = max(40, round(sample_rate * 0.02))
    frame_energy: list[tuple[float, float]] = []
    for start in range(0, len(samples) // 2, frame_samples):
        end = min(len(samples) // 2, start + frame_samples)
        if end - start < frame_samples // 2:
            continue
        left_energy = 0.0
        right_energy = 0.0
        for index in range(start, end):
            left = float(samples[index * 2])
            right = float(samples[index * 2 + 1])
            left_energy += left * left
            right_energy += right * right
        divisor = max(1, end - start)
        frame_energy.append(
            (math.sqrt(left_energy / divisor), math.sqrt(right_energy / divisor))
        )
    if not frame_energy:
        return False
    peaks = sorted(max(left, right) for left, right in frame_energy)
    percentile_index = min(len(peaks) - 1, round((len(peaks) - 1) * 0.9))
    active_threshold = max(96.0, peaks[percentile_index] * 0.12)
    active = [
        pair for pair in frame_energy if max(pair) >= active_threshold
    ]
    minimum_active_frames = max(25, round(0.75 / 0.02))
    if len(active) < minimum_active_frames:
        return False
    left_dominant = 0
    right_dominant = 0
    dominance_ratio = 10 ** (8.0 / 20.0)
    for left, right in active:
        if left > max(1.0, right) * dominance_ratio:
            left_dominant += 1
        elif right > max(1.0, left) * dominance_ratio:
            right_dominant += 1
    minimum_dominant = max(8, math.ceil(len(active) * 0.06))
    if left_dominant < minimum_dominant or right_dominant < minimum_dominant:
        return False

    left_square = 0.0
    right_square = 0.0
    cross = 0.0
    difference_square = 0.0
    for index in range(len(samples) // 2):
        left = float(samples[index * 2])
        right = float(samples[index * 2 + 1])
        left_square += left * left
        right_square += right * right
        cross += left * right
        difference = left - right
        difference_square += difference * difference
    if left_square <= 0.0 or right_square <= 0.0:
        return False
    correlation = cross / math.sqrt(left_square * right_square)
    side_ratio = difference_square / max(1.0, left_square + right_square)
    return abs(correlation) < 0.9 and side_ratio > 0.08


def _optional_text(value: object) -> str | None:
    text = "".join(
        character
        for character in str(value or "")
        if character.isprintable() and character not in "\r\n\t"
    ).strip()[:160]
    return text or None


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
    *,
    stream_index: int | None = None,
    audio_ordinal: int = 0,
    channel_index: int | None = None,
) -> Path:
    temp = tempfile.NamedTemporaryFile(
        prefix="pretty-listener-import-", suffix=".wav", delete=False
    )
    wav_path = Path(temp.name)
    temp.close()
    command = build_extract_audio_command(
        media_path,
        wav_path,
        stream_index=stream_index,
        audio_ordinal=audio_ordinal,
        channel_index=channel_index,
    )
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


def extract_planned_audio_to_temp_wavs(
    media_path: Path,
    plans: Iterable[AudioExtractionPlan],
    run_fn: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> list[Path]:
    """Extract a plan atomically, falling back to the legacy primary mix."""

    extracted: list[Path] = []
    try:
        for plan in plans:
            extracted.append(
                extract_audio_to_temp_wav(
                    media_path,
                    run_fn=run_fn,
                    stream_index=plan.stream_index,
                    audio_ordinal=plan.audio_ordinal,
                    channel_index=plan.channel_index,
                )
            )
    except Exception:
        for path in extracted:
            path.unlink(missing_ok=True)
        return [extract_audio_to_temp_wav(media_path, run_fn=run_fn)]
    return extracted or [extract_audio_to_temp_wav(media_path, run_fn=run_fn)]


def analyze_media_file(
    media_path: str,
    relative_path: str,
    timeline_started_at: float,
    timeline_offset_seconds: float,
    job_id: str | None = None,
    dialog_id: int | None = None,
    file_index: int | None = None,
    event_queue: Any | None = None,
    diarization_backend: str | None = None,
    audio_plan: AudioExtractionPlan | None = None,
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
        selected_plan = audio_plan or AudioExtractionPlan(stream_index=None)
        try:
            wav_path = extract_audio_to_temp_wav(
                path,
                stream_index=selected_plan.stream_index,
                audio_ordinal=selected_plan.audio_ordinal,
                channel_index=selected_plan.channel_index,
            )
        except RuntimeError as exc:
            raise RuntimeError(
                f"не удалось извлечь "
                f"{selected_plan.label}: {exc}"
            ) from exc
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

        timeline_origin = timeline_started_at + timeline_offset_seconds
        requested_backend = (
            diarization_backend
            or os.environ.get("PRETTY_LISTENER_DIARIZATION_BACKEND", "auto")
        ).strip().lower()
        strict_community = os.environ.get(
            "PRETTY_LISTENER_DIARIZATION_STRICT", ""
        ).strip().lower() in {"1", "true", "yes", "on"}
        actual_backend = "legacy"
        model_revision: str | None = None
        speaker_activities: list[SpeakerActivity] = []
        turns: list[SpeakerTurn]
        if requested_backend not in {"auto", "community", "legacy"}:
            raise RuntimeError(
                "Unknown diarization backend: " + requested_backend
            )
        if requested_backend in {"auto", "community"}:
            try:
                progress_callback(
                    "speech_scan",
                    0,
                    1,
                    "Community-1 speaker diarization",
                )
                community_result = diarize_with_community(wav_path)
                turns, speaker_activities = community_result_to_turns(
                    community_result,
                    pcm_bytes=pcm_bytes,
                    timeline_origin=timeline_origin,
                    device_name=f"media:{relative_path}",
                )
                actual_backend = COMMUNITY_BACKEND
                model_revision = community_result.model_revision
                progress_callback(
                    "speech_scan",
                    1,
                    1,
                    f"Community-1: {len(turns)} exclusive turns",
                )
            except Exception as exc:
                if strict_community:
                    raise RuntimeError(str(exc)) from exc
                logger.warning(
                    "Community-1 unavailable; using legacy diarization file=%s: %s",
                    relative_path,
                    exc,
                )
                warnings.append(
                    f"{relative_path}: Community-1 недоступен, "
                    "использован резервный алгоритм: "
                    f"{exc}"
                )
                turns = []
        else:
            turns = []
        if actual_backend == "legacy":
            turns = SpeakerTurnAnalyzer(
                speech_region_finder=find_media_speech_regions,
            ).analyze(
                pcm_bytes=pcm_bytes,
                sample_rate=SAMPLE_RATE,
                source="remote",
                started_at=timeline_origin,
                device_name=f"media:{relative_path}",
                progress_callback=progress_callback,
            )
            speaker_activities = [
                SpeakerActivity(
                    started_at=turn.started_at,
                    ended_at=turn.ended_at,
                    local_cluster_id=turn.local_cluster_id,
                    is_exclusive=is_exclusive,
                    backend="legacy",
                    model_revision="speaker-turn-analyzer-v1",
                )
                for is_exclusive in (False, True)
                for turn in turns
                if turn.local_cluster_id is not None
            ]
            model_revision = "speaker-turn-analyzer-v1"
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
            speaker_activities=speaker_activities,
            diarization_backend=actual_backend,
            diarization_model_revision=model_revision,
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
            diarization_backend="failed",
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

        turns = SpeakerTurnAnalyzer(
            speech_region_finder=find_media_speech_regions,
        ).analyze(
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
        diarization_backend: str | None = None,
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
        self.diarization_backend = diarization_backend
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
        audio_plan: AudioExtractionPlan | None = None,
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
            self.diarization_backend,
            audio_plan,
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
