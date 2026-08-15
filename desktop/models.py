from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Source = Literal["self", "remote"]
ProcessingKind = Literal["media_import", "live_batch"]
ProcessingStage = Literal[
    "extracting",
    "speech_scan",
    "voiceprint_windows",
    "turn_cutting",
    "transcribing",
    "saving",
    "done",
    "failed",
]


@dataclass(frozen=True)
class AudioBatch:
    source: Source
    started_at: float
    ended_at: float
    sample_rate: int
    pcm_bytes: bytes
    device_name: str | None = None
    speaker_voiceprint: list[float] | None = None
    local_cluster_id: int | None = None

    @property
    def duration_ms(self) -> int:
        return max(0, round((self.ended_at - self.started_at) * 1000))


@dataclass(frozen=True)
class SpeakerTurn:
    source: Source
    started_at: float
    ended_at: float
    sample_rate: int
    pcm_bytes: bytes
    device_name: str | None = None
    speaker_voiceprint: list[float] | None = None
    clustering_voiceprint: list[float] | None = None
    local_cluster_id: int | None = None
    voiceprint_window_count: int = 0
    speech_duration: float | None = None
    merge_reason: str | None = None
    is_confident_voiceprint: bool = False
    audio_path: str | None = None
    audio_start_seconds: float | None = None
    audio_end_seconds: float | None = None
    diarization_backend: str | None = None
    diarization_model_revision: str | None = None

    @property
    def duration_ms(self) -> int:
        return max(0, round((self.ended_at - self.started_at) * 1000))


@dataclass(frozen=True)
class SpeakerActivity:
    """One local-speaker activity interval produced by a diarization model."""

    started_at: float
    ended_at: float
    local_cluster_id: int
    is_exclusive: bool
    backend: str
    model_revision: str

    @property
    def duration_ms(self) -> int:
        return max(0, round((self.ended_at - self.started_at) * 1000))


@dataclass(frozen=True)
class TranscriptionResult:
    source: Source
    started_at: float
    ended_at: float
    recognized_at: float
    language: str | None
    language_probability: float | None
    text: str
    device_name: str | None = None
    speaker_voiceprint: list[float] | None = None
    clustering_voiceprint: list[float] | None = None
    local_cluster_id: int | None = None
    assigned_speaker_id: int | None = None
    voiceprint_quality: dict[str, Any] | None = None
    allow_context_speaker_assignment: bool = True

    @property
    def duration_ms(self) -> int:
        return max(0, round((self.ended_at - self.started_at) * 1000))


@dataclass(frozen=True)
class Utterance:
    id: int
    source: Source
    started_at: float
    ended_at: float
    recognized_at: float
    language: str | None
    language_probability: float | None
    text: str
    duration_ms: int
    dialog_id: int | None = None
    device_name: str | None = None
    speaker_id: int | None = None
    speaker_display_name: str | None = None
    revision: int = 1
    updated_at: float | None = None


@dataclass(frozen=True)
class DialogSummary:
    id: int
    title: str
    created_at: float
    updated_at: float
    utterance_count: int
    last_utterance_at: float | None


@dataclass(frozen=True)
class DialogSummaryResult:
    id: int
    dialog_id: int
    model_name: str
    model_label: str
    prompt_version: str
    summary_text: str
    source_utterance_count: int
    created_at: float
    completed_at: float
    revision: int = 1
    updated_at: float | None = None


@dataclass(frozen=True)
class SpeakerSummary:
    id: int
    display_name: str
    canonical_speaker_id: int | None
    canonical_display_name: str
    utterance_count: int
    voiceprint_count: int
    created_at: float
    updated_at: float


@dataclass(frozen=True)
class SpeakerProfile:
    speaker_id: int
    display_name: str
    utterance_count: int
    voiceprint_count: int
    centroid: list[float]
    is_default_name: bool

    @property
    def is_stable(self) -> bool:
        return (
            not self.is_default_name
            or self.utterance_count >= 3
            or self.voiceprint_count >= 3
        )


@dataclass(frozen=True)
class SpeakerClusterPlan:
    assignments: dict[int, int | None]
    provisional_cluster_ids: frozenset[int] = frozenset()


@dataclass(frozen=True)
class ActivityUpdate:
    source: Source
    device_name: str | None
    is_voice: bool
    speech_probability: float
    rms_level: float
    recording: bool
    silence_elapsed_ms: int
    silence_limit_ms: int
    updated_at: float

    @property
    def progress_percent(self) -> int:
        if not self.recording:
            return 0
        if self.is_voice:
            return 0
        if self.silence_limit_ms <= 0:
            return 100
        value = round((self.silence_elapsed_ms / self.silence_limit_ms) * 100)
        return max(0, min(100, value))


@dataclass(frozen=True)
class ProcessingProgress:
    job_id: str
    kind: ProcessingKind
    stage: ProcessingStage
    completed_units: int
    total_units: int | None
    percent: int | None
    label: str
    detail: str | None
    updated_at: float

    @property
    def progress_percent(self) -> int:
        if self.percent is not None:
            return max(0, min(100, self.percent))
        if not self.total_units:
            return 0
        value = round((self.completed_units / self.total_units) * 100)
        return max(0, min(100, value))


@dataclass(frozen=True)
class ModelLoadProgress:
    model_size: str
    stage: str
    downloaded_bytes: int | None
    total_bytes: int | None
    detail: str | None
    updated_at: float
    speed_bps: float | None = None
    eta_seconds: float | None = None
    route: str | None = None
    engine: str | None = None
    retry_count: int = 0
    resumed_bytes: int = 0

    @property
    def percent(self) -> int | None:
        if self.downloaded_bytes is None or not self.total_bytes:
            return None
        value = round((self.downloaded_bytes / self.total_bytes) * 100)
        return max(0, min(100, value))


@dataclass(frozen=True)
class SpeakerAssignmentPlan:
    job_id: str
    dialog_id: int
    kind: ProcessingKind
    cluster_results: list[TranscriptionResult]
    unknown_results: list[TranscriptionResult] = field(default_factory=list)


@dataclass(frozen=True)
class TranscribedTurnResult:
    job_id: str
    dialog_id: int
    result: TranscriptionResult
    file_index: int | None
    turn_index: int
    total_turns: int
