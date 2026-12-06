from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
from pathlib import Path
import struct
import threading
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
    SILERO_CONTEXT_SAMPLES,
    SILERO_SILENCE_THRESHOLD,
    SILERO_SPEECH_THRESHOLD,
    SILERO_WINDOW_SAMPLES,
    START_VOICED_FRAMES,
    VAD_MODE,
)
from .models import ActivityUpdate, AudioBatch, Source


@dataclass(frozen=True)
class SpeechDecision:
    is_speech: bool
    speech_probability: float
    rms_level: float


class SpeechDetector(Protocol):
    def process_frame(
        self, frame: bytes, sample_rate: int, sample_width_bytes: int
    ) -> SpeechDecision:
        ...


class Vad(Protocol):
    def is_speech(self, frame: bytes, sample_rate: int) -> bool:
        ...


class _NativeWebRtcVad:
    """Minimal adapter for old ``webrtcvad`` wheels on modern setuptools.

    ``webrtcvad==2.0.10`` imports ``pkg_resources`` only to expose its package
    version.  New setuptools releases no longer ship that compatibility module,
    while the bundled ``_webrtcvad`` extension and its VAD API still work.  Use
    the native extension directly when importing the thin Python wrapper fails.
    """

    def __init__(self, mode: int) -> None:
        import _webrtcvad

        self._module = _webrtcvad
        self._handle = _webrtcvad.create()
        _webrtcvad.init(self._handle)
        _webrtcvad.set_mode(self._handle, mode)

    def is_speech(self, frame: bytes, sample_rate: int) -> bool:
        return bool(
            self._module.process(
                self._handle,
                sample_rate,
                frame,
                len(frame) // 2,
            )
        )


class WebRtcVad:
    def __init__(self, mode: int = VAD_MODE) -> None:
        try:
            import webrtcvad
        except ImportError as exc:
            try:
                self._vad = _NativeWebRtcVad(mode)
            except ImportError:
                raise RuntimeError(
                    "Missing dependency 'webrtcvad'. "
                    "Install the project dependencies first."
                ) from exc
        else:
            self._vad = webrtcvad.Vad(mode)

    def is_speech(self, frame: bytes, sample_rate: int) -> bool:
        return self._vad.is_speech(frame, sample_rate)


class BooleanVadAdapter:
    def __init__(self, vad: Vad) -> None:
        self._vad = vad

    def process_frame(
        self, frame: bytes, sample_rate: int, sample_width_bytes: int
    ) -> SpeechDecision:
        rms_level = normalized_pcm_rms(frame, sample_width_bytes)
        is_speech = self._vad.is_speech(frame, sample_rate)
        return SpeechDecision(
            is_speech=is_speech,
            speech_probability=1.0 if is_speech else 0.0,
            rms_level=rms_level,
        )


class WebRtcSpeechDetector:
    def __init__(
        self,
        source: Source,
        mode: int = VAD_MODE,
        min_voice_rms: float = MIN_VOICE_RMS,
        self_voice_rms_margin: float = SELF_VOICE_RMS_MARGIN,
        noise_floor_alpha: float = NOISE_FLOOR_ALPHA,
    ) -> None:
        self.source = source
        self.vad = WebRtcVad(mode)
        self.min_voice_rms = min_voice_rms
        self.self_voice_rms_margin = self_voice_rms_margin
        self.noise_floor_alpha = noise_floor_alpha
        self._noise_floor: float | None = None

    def process_frame(
        self, frame: bytes, sample_rate: int, sample_width_bytes: int
    ) -> SpeechDecision:
        rms_level = normalized_pcm_rms(frame, sample_width_bytes)
        raw_is_speech = self.vad.is_speech(frame, sample_rate)
        is_speech = self._is_effective_speech(raw_is_speech, rms_level)
        self._update_noise_floor(rms_level, raw_is_speech)
        return SpeechDecision(
            is_speech=is_speech,
            speech_probability=1.0 if is_speech else 0.0,
            rms_level=rms_level,
        )

    def _is_effective_speech(self, raw_is_speech: bool, rms_level: float) -> bool:
        if not raw_is_speech or rms_level < self.min_voice_rms:
            return False
        if self.source != "self":
            return True
        if self._noise_floor is None:
            # Capture can start in the middle of an utterance. Until WebRTC
            # observes actual background audio, trust its speech decision and
            # the absolute RMS gate rather than learning the voice as noise.
            return True
        return rms_level >= self._noise_floor + self.self_voice_rms_margin

    def _update_noise_floor(self, rms_level: float, raw_is_speech: bool) -> None:
        if self.source != "self" or raw_is_speech:
            return
        if self._noise_floor is None:
            self._noise_floor = rms_level
            return
        alpha = self.noise_floor_alpha
        self._noise_floor = (self._noise_floor * (1.0 - alpha)) + (rms_level * alpha)


class _SharedSileroSession:
    _lock = threading.Lock()
    _session = None
    _numpy = None

    @classmethod
    def session(cls):
        with cls._lock:
            if cls._session is not None and cls._numpy is not None:
                return cls._session, cls._numpy

            try:
                import numpy as np
                import onnxruntime
                from faster_whisper.utils import get_assets_path
            except ImportError as exc:
                raise RuntimeError(
                    "Missing Silero VAD dependencies. Install 'onnxruntime' and "
                    "'faster-whisper' first."
                ) from exc

            model_path = Path(get_assets_path()) / "silero_vad_v6.onnx"
            if not model_path.exists():
                raise RuntimeError(f"Silero VAD model was not found: {model_path}")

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
            return cls._session, cls._numpy


class SileroStreamingVad:
    def __init__(
        self,
        speech_threshold: float = SILERO_SPEECH_THRESHOLD,
        silence_threshold: float = SILERO_SILENCE_THRESHOLD,
        window_samples: int = SILERO_WINDOW_SAMPLES,
        context_samples: int = SILERO_CONTEXT_SAMPLES,
    ) -> None:
        if silence_threshold >= speech_threshold:
            raise ValueError("silence_threshold must be lower than speech_threshold.")
        self.speech_threshold = speech_threshold
        self.silence_threshold = silence_threshold
        self.window_samples = window_samples
        self.context_samples = context_samples
        self._session, self._np = _SharedSileroSession.session()
        self._h = self._np.zeros((1, 1, 128), dtype="float32")
        self._c = self._np.zeros((1, 1, 128), dtype="float32")
        self._context = self._np.zeros((1, self.context_samples), dtype="float32")
        self._pending = self._np.zeros((0,), dtype="float32")
        self._last_probability = 0.0
        self._speech_state = False

    def process_frame(
        self, frame: bytes, sample_rate: int, sample_width_bytes: int
    ) -> SpeechDecision:
        if sample_rate != SAMPLE_RATE:
            raise ValueError("Silero VAD expects 16 kHz audio.")
        if sample_width_bytes != 2:
            raise ValueError("Silero VAD expects 16-bit PCM audio.")

        rms_level = normalized_pcm_rms(frame, sample_width_bytes)
        samples = self._np.frombuffer(frame, dtype="<i2").astype("float32") / 32768.0
        if self._pending.size:
            self._pending = self._np.concatenate([self._pending, samples])
        else:
            self._pending = samples

        probabilities: list[float] = []
        while self._pending.size >= self.window_samples:
            window = self._pending[: self.window_samples]
            self._pending = self._pending[self.window_samples :]
            probabilities.append(self._process_window(window))

        probability = max(probabilities) if probabilities else self._last_probability
        self._last_probability = probability
        if self._speech_state:
            if probability < self.silence_threshold:
                self._speech_state = False
        elif probability >= self.speech_threshold:
            self._speech_state = True

        return SpeechDecision(
            is_speech=self._speech_state,
            speech_probability=max(0.0, min(1.0, probability)),
            rms_level=rms_level,
        )

    def _process_window(self, window) -> float:
        model_input = self._np.concatenate([self._context[0], window]).reshape(1, -1)
        model_input = model_input.astype("float32", copy=False)
        output, self._h, self._c = self._session.run(
            None,
            {"input": model_input, "h": self._h, "c": self._c},
        )
        self._context = window[-self.context_samples :].reshape(1, -1)
        return float(output.reshape(-1)[0])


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
    speech_threshold: float = SILERO_SPEECH_THRESHOLD
    silence_threshold: float = SILERO_SILENCE_THRESHOLD
    max_segment_ms: int = 30_000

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
        return max(1, math.ceil(self.silence_end_ms / self.frame_ms))

    @property
    def max_segment_frames(self) -> int | None:
        if self.max_segment_ms <= 0:
            return None
        return max(1, self.max_segment_ms // self.frame_ms)


class AudioSegmenter:
    """Turns fixed-size PCM frames into speech batches for one audio source."""

    def __init__(
        self,
        source: Source,
        device_name: str | None = None,
        speech_detector: SpeechDetector | None = None,
        vad: Vad | None = None,
        config: SegmenterConfig | None = None,
    ) -> None:
        self.source = source
        self.device_name = device_name
        self.config = config or SegmenterConfig()
        self.detector_warning: str | None = None
        if speech_detector is not None:
            self.speech_detector = speech_detector
        elif vad is not None:
            self.speech_detector = BooleanVadAdapter(vad)
        else:
            try:
                self.speech_detector = SileroStreamingVad(
                    speech_threshold=self.config.speech_threshold,
                    silence_threshold=self.config.silence_threshold,
                )
            except Exception as exc:
                self.detector_warning = (
                    f"Silero VAD unavailable for {device_name or source}; "
                    f"using WebRTC fallback: {exc}"
                )
                self.speech_detector = WebRtcSpeechDetector(
                    source=source,
                    min_voice_rms=self.config.min_voice_rms,
                    self_voice_rms_margin=self.config.self_voice_rms_margin,
                    noise_floor_alpha=self.config.noise_floor_alpha,
                )

        self._pre_roll: deque[tuple[float, bytes]] = deque(
            maxlen=self.config.pre_roll_frames
        )
        self._recording = False
        self._continue_after_split = False
        self._frames: list[bytes] = []
        self._started_at: float | None = None
        self._last_frame_end: float | None = None
        self._voiced_run = 0
        self._silent_run = 0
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
        decision = self.speech_detector.process_frame(
            frame, self.config.sample_rate, self.config.sample_width_bytes
        )

        if not self._recording:
            self._pre_roll.append((frame_started_at, frame))
            continuing_speech = self._continue_after_split and decision.is_speech
            self._continue_after_split = False
            self._voiced_run = self._voiced_run + 1 if decision.is_speech else 0
            if (
                not continuing_speech
                and self._voiced_run < self.config.start_voiced_frames
            ):
                self._set_activity(decision, frame_ended_at)
                return None

            self._recording = True
            self._silent_run = 0
            self._frames = [stored_frame for _, stored_frame in self._pre_roll]
            self._started_at = self._pre_roll[0][0]
            self._set_activity(decision, frame_ended_at)
            return None

        self._frames.append(frame)
        if decision.is_speech:
            self._silent_run = 0
        else:
            self._silent_run += 1
        self._set_activity(decision, frame_ended_at)

        if self._silent_run >= self.config.silence_end_frames:
            return self._finish(frame_ended_at)
        if (
            self.config.max_segment_frames is not None
            and len(self._frames) >= self.config.max_segment_frames
        ):
            batch = self._finish(frame_ended_at)
            self._continue_after_split = decision.is_speech
            return batch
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
        self._continue_after_split = False
        self._frames = []
        self._started_at = None
        self._last_frame_end = None
        self._voiced_run = 0
        self._silent_run = 0
        self._pre_roll.clear()

    def _set_activity(self, decision: SpeechDecision, frame_ended_at: float) -> None:
        self.last_activity = ActivityUpdate(
            source=self.source,
            device_name=self.device_name,
            is_voice=decision.is_speech,
            speech_probability=decision.speech_probability,
            rms_level=decision.rms_level,
            recording=self._recording,
            silence_elapsed_ms=self._silent_run * self.config.frame_ms,
            silence_limit_ms=self.config.silence_end_ms,
            updated_at=frame_ended_at,
        )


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
