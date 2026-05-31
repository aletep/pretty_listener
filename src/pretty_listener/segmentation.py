from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
import struct
from typing import Protocol

from .config import (
    FRAME_MS,
    MIN_VOICE_RMS,
    NOISE_FLOOR_ALPHA,
    PRE_ROLL_MS,
    SAMPLE_RATE,
    SAMPLE_WIDTH_BYTES,
    SELF_VOICE_RMS_MARGIN,
    SILENCE_END_MS,
    START_VOICED_FRAMES,
    VAD_MODE,
)
from .models import ActivityUpdate, AudioBatch, Source


class Vad(Protocol):
    def is_speech(self, frame: bytes, sample_rate: int) -> bool:
        ...


class WebRtcVad:
    def __init__(self, mode: int = VAD_MODE) -> None:
        try:
            import webrtcvad
        except ImportError as exc:
            raise RuntimeError(
                "Missing dependency 'webrtcvad'. Install the project dependencies first."
            ) from exc
        self._vad = webrtcvad.Vad(mode)

    def is_speech(self, frame: bytes, sample_rate: int) -> bool:
        return self._vad.is_speech(frame, sample_rate)


@dataclass(frozen=True)
class SegmenterConfig:
    sample_rate: int = SAMPLE_RATE
    frame_ms: int = FRAME_MS
    sample_width_bytes: int = SAMPLE_WIDTH_BYTES
    pre_roll_ms: int = PRE_ROLL_MS
    silence_end_ms: int = SILENCE_END_MS
    start_voiced_frames: int = START_VOICED_FRAMES
    min_voice_rms: float = MIN_VOICE_RMS
    self_voice_rms_margin: float = SELF_VOICE_RMS_MARGIN
    noise_floor_alpha: float = NOISE_FLOOR_ALPHA

    @property
    def frame_bytes(self) -> int:
        return int(self.sample_rate * self.frame_ms / 1000) * self.sample_width_bytes

    @property
    def frame_seconds(self) -> float:
        return self.frame_ms / 1000.0

    @property
    def pre_roll_frames(self) -> int:
        return max(1, self.pre_roll_ms // self.frame_ms)

    @property
    def silence_end_frames(self) -> int:
        return max(1, self.silence_end_ms // self.frame_ms)


class AudioSegmenter:
    """Turns fixed-size PCM frames into speech batches for one audio source."""

    def __init__(
        self,
        source: Source,
        device_name: str | None = None,
        vad: Vad | None = None,
        config: SegmenterConfig | None = None,
    ) -> None:
        self.source = source
        self.device_name = device_name
        self.config = config or SegmenterConfig()
        self.vad = vad or WebRtcVad()
        self._pre_roll: deque[tuple[float, bytes]] = deque(
            maxlen=self.config.pre_roll_frames
        )
        self._recording = False
        self._frames: list[bytes] = []
        self._started_at: float | None = None
        self._last_frame_end: float | None = None
        self._voiced_run = 0
        self._silent_run = 0
        self._noise_floor: float | None = None
        self.last_activity: ActivityUpdate | None = None

    @property
    def frame_bytes(self) -> int:
        return self.config.frame_bytes

    def process_frame(self, frame: bytes, frame_started_at: float) -> AudioBatch | None:
        if len(frame) != self.config.frame_bytes:
            raise ValueError(
                f"Expected {self.config.frame_bytes} bytes per frame, got {len(frame)}."
            )

        frame_ended_at = frame_started_at + self.config.frame_seconds
        self._last_frame_end = frame_ended_at
        rms_level = normalized_pcm_rms(frame, self.config.sample_width_bytes)
        raw_is_voice = self.vad.is_speech(frame, self.config.sample_rate)
        is_voice = self._is_effective_voice(raw_is_voice, rms_level)
        self._update_noise_floor(rms_level, is_voice)

        if not self._recording:
            self._pre_roll.append((frame_started_at, frame))
            self._voiced_run = self._voiced_run + 1 if is_voice else 0
            if self._voiced_run < self.config.start_voiced_frames:
                self._set_activity(is_voice, rms_level, frame_ended_at)
                return None

            self._recording = True
            self._silent_run = 0
            self._frames = [stored_frame for _, stored_frame in self._pre_roll]
            self._started_at = self._pre_roll[0][0]
            self._set_activity(is_voice, rms_level, frame_ended_at)
            return None

        self._frames.append(frame)
        if is_voice:
            self._silent_run = 0
        else:
            self._silent_run += 1
        self._set_activity(is_voice, rms_level, frame_ended_at)

        if self._silent_run >= self.config.silence_end_frames:
            return self._finish(frame_ended_at)
        return None

    def flush(self, ended_at: float | None = None) -> AudioBatch | None:
        if not self._recording or not self._frames:
            self._reset()
            return None
        return self._finish(ended_at or self._last_frame_end or self._started_at or 0.0)

    def _finish(self, ended_at: float) -> AudioBatch:
        if self._started_at is None:
            raise RuntimeError("Cannot finish a segment that never started.")
        batch = AudioBatch(
            source=self.source,
            device_name=self.device_name,
            started_at=self._started_at,
            ended_at=ended_at,
            sample_rate=self.config.sample_rate,
            pcm_bytes=b"".join(self._frames),
        )
        self._reset()
        return batch

    def _reset(self) -> None:
        self._recording = False
        self._frames = []
        self._started_at = None
        self._last_frame_end = None
        self._voiced_run = 0
        self._silent_run = 0
        self._pre_roll.clear()

    def _set_activity(
        self, is_voice: bool, rms_level: float, frame_ended_at: float
    ) -> None:
        self.last_activity = ActivityUpdate(
            source=self.source,
            device_name=self.device_name,
            is_voice=is_voice,
            rms_level=rms_level,
            recording=self._recording,
            silence_elapsed_ms=self._silent_run * self.config.frame_ms,
            silence_limit_ms=self.config.silence_end_ms,
            updated_at=frame_ended_at,
        )

    def _is_effective_voice(self, raw_is_voice: bool, rms_level: float) -> bool:
        if not raw_is_voice or rms_level < self.config.min_voice_rms:
            return False
        if self.source != "self":
            return True
        if self._noise_floor is None:
            self._noise_floor = rms_level
        return rms_level >= self._noise_floor + self.config.self_voice_rms_margin

    def _update_noise_floor(self, rms_level: float, is_voice: bool) -> None:
        if self.source != "self":
            return
        if self._noise_floor is None:
            self._noise_floor = rms_level
            return
        if self._recording and is_voice:
            return
        alpha = self.config.noise_floor_alpha
        self._noise_floor = (self._noise_floor * (1.0 - alpha)) + (rms_level * alpha)


def normalized_pcm_rms(frame: bytes, sample_width_bytes: int = SAMPLE_WIDTH_BYTES) -> float:
    if not frame:
        return 0.0
    if sample_width_bytes != 2:
        raise ValueError("Only 16-bit PCM RMS is supported.")
    sample_count = len(frame) // sample_width_bytes
    if sample_count == 0:
        return 0.0
    samples = struct.unpack(f"<{sample_count}h", frame[: sample_count * 2])
    square_sum = sum(sample * sample for sample in samples)
    return min(1.0, math.sqrt(square_sum / sample_count) / 32768.0)
