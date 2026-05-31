from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Source = Literal["self", "remote"]


@dataclass(frozen=True)
class AudioBatch:
    source: Source
    started_at: float
    ended_at: float
    sample_rate: int
    pcm_bytes: bytes
    device_name: str | None = None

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
    device_name: str | None = None


@dataclass(frozen=True)
class ActivityUpdate:
    source: Source
    device_name: str | None
    is_voice: bool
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
