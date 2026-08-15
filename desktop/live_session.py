from __future__ import annotations

import threading
import time
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass
from enum import Enum
from typing import Literal

import numpy as np

from .models import AudioBatch, Source

LiveDeviceKey = tuple[Source, str]
ScheduleReason = Literal[
    "dispatched",
    "queued",
    "duplicate",
    "stale_session",
    "queue_full",
]


class LiveSessionState(str, Enum):
    IDLE = "idle"
    LISTENING = "listening"
    STOPPING_CAPTURE = "stopping_capture"
    DRAINING = "draining"


@dataclass(frozen=True)
class LiveBatchEnvelope:
    """A captured batch with an immutable session and per-device sequence."""

    session_id: str
    sequence: int
    batch: AudioBatch
    captured_at: float

    @property
    def device_key(self) -> LiveDeviceKey:
        return live_device_key(self.batch)


@dataclass(frozen=True)
class LiveScheduleResult:
    accepted: bool
    reason: ScheduleReason
    envelope: LiveBatchEnvelope
    dispatch: LiveBatchEnvelope | None
    pending_for_device: int


@dataclass(frozen=True)
class LiveSchedulerStats:
    accepted: int
    completed: int
    duplicates: int
    stale: int
    overflow: int
    active: int
    pending: int
    peak_pending_for_device: int


@dataclass(frozen=True)
class LiveEchoDecision:
    batch: AudioBatch
    is_echo: bool
    correlation: float | None = None
    residual_ratio: float | None = None
    coverage_ratio: float | None = None
    lag_seconds: float | None = None
    remote_device_name: str | None = None

    @property
    def should_drop(self) -> bool:
        return self.is_echo


def live_device_key(batch: AudioBatch) -> LiveDeviceKey:
    # Including source in the key is intentional. A microphone and a loopback
    # with the same backend label must never share ordering or queue state.
    name = batch.device_name or f"<{batch.source}>"
    return (batch.source, name)


class LiveSession:
    """Thread-safe capture ingress and stop/drain state machine.

    Capture callbacks call :meth:`push` directly. The envelope is stored before
    any GUI wake-up signal is emitted, so a final AudioSegmenter.flush() batch
    cannot be stranded in a queued GUI event while capture is being stopped.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._state = LiveSessionState.IDLE
        self._session_id: str | None = None
        self._sequences: dict[LiveDeviceKey, int] = defaultdict(int)
        self._ingress: deque[LiveBatchEnvelope] = deque()
        self._rejected_stale = 0
        self._rejected_closed = 0

    @property
    def state(self) -> LiveSessionState:
        with self._lock:
            return self._state

    @property
    def session_id(self) -> str | None:
        with self._lock:
            return self._session_id

    @property
    def ingress_count(self) -> int:
        with self._lock:
            return len(self._ingress)

    @property
    def rejected_stale(self) -> int:
        with self._lock:
            return self._rejected_stale

    @property
    def rejected_closed(self) -> int:
        with self._lock:
            return self._rejected_closed

    def start(self, session_id: str | None = None) -> str:
        with self._lock:
            if self._state is not LiveSessionState.IDLE:
                raise RuntimeError(
                    f"Cannot start live session while state is {self._state.value}."
                )
            value = str(session_id or uuid.uuid4().hex).strip()
            if not value:
                raise ValueError("Live session id cannot be empty.")
            self._session_id = value
            self._state = LiveSessionState.LISTENING
            self._sequences.clear()
            self._ingress.clear()
            return value

    def push(
        self,
        session_id: str,
        batch: AudioBatch,
        *,
        captured_at: float | None = None,
    ) -> LiveBatchEnvelope | None:
        with self._lock:
            if session_id != self._session_id:
                self._rejected_stale += 1
                return None
            if self._state not in {
                LiveSessionState.LISTENING,
                LiveSessionState.STOPPING_CAPTURE,
            }:
                self._rejected_closed += 1
                return None
            key = live_device_key(batch)
            self._sequences[key] += 1
            envelope = LiveBatchEnvelope(
                session_id=session_id,
                sequence=self._sequences[key],
                batch=batch,
                captured_at=(time.monotonic() if captured_at is None else captured_at),
            )
            self._ingress.append(envelope)
            return envelope

    def begin_stop(self, session_id: str) -> None:
        with self._lock:
            self._require_session(session_id)
            if self._state is LiveSessionState.STOPPING_CAPTURE:
                return
            if self._state is not LiveSessionState.LISTENING:
                raise RuntimeError(
                    f"Cannot stop capture while state is {self._state.value}."
                )
            self._state = LiveSessionState.STOPPING_CAPTURE

    def capture_stopped(self, session_id: str) -> None:
        with self._lock:
            self._require_session(session_id)
            if self._state is LiveSessionState.DRAINING:
                return
            if self._state is not LiveSessionState.STOPPING_CAPTURE:
                raise RuntimeError(
                    "Capture can only finish after begin_stop()."
                )
            self._state = LiveSessionState.DRAINING

    def drain_ingress(self, session_id: str) -> tuple[LiveBatchEnvelope, ...]:
        with self._lock:
            self._require_session(session_id)
            drained = tuple(self._ingress)
            self._ingress.clear()
            return drained

    def finish(self, session_id: str, *, scheduler_idle: bool) -> None:
        with self._lock:
            self._require_session(session_id)
            if self._state is not LiveSessionState.DRAINING:
                raise RuntimeError(
                    f"Cannot finish live session while state is {self._state.value}."
                )
            if self._ingress or not scheduler_idle:
                raise RuntimeError("Live session still has captured or scheduled batches.")
            self._state = LiveSessionState.IDLE
            self._session_id = None
            self._sequences.clear()

    def abort(self, session_id: str | None = None) -> None:
        with self._lock:
            if session_id is not None:
                self._require_session(session_id)
            self._state = LiveSessionState.IDLE
            self._session_id = None
            self._sequences.clear()
            self._ingress.clear()

    def _require_session(self, session_id: str) -> None:
        if session_id != self._session_id:
            raise RuntimeError("Stale live session id.")


class BoundedLiveBatchScheduler:
    """Per-device FIFO with one active batch and a bounded pending queue."""

    def __init__(
        self,
        session_id: str,
        max_pending_per_device: int | None = 2,
    ) -> None:
        value = str(session_id).strip()
        if not value:
            raise ValueError("Live scheduler session id cannot be empty.")
        if max_pending_per_device is not None and max_pending_per_device < 0:
            raise ValueError("max_pending_per_device cannot be negative.")
        self.session_id = value
        self.max_pending_per_device = max_pending_per_device
        self._active: dict[LiveDeviceKey, LiveBatchEnvelope] = {}
        self._pending: dict[LiveDeviceKey, deque[LiveBatchEnvelope]] = defaultdict(
            deque
        )
        self._seen: set[tuple[LiveDeviceKey, int]] = set()
        self._accepted = 0
        self._completed = 0
        self._duplicates = 0
        self._stale = 0
        self._overflow = 0
        self._peak_pending_for_device = 0

    @property
    def active_count(self) -> int:
        return len(self._active)

    @property
    def pending_count(self) -> int:
        return sum(len(queue) for queue in self._pending.values())

    @property
    def is_idle(self) -> bool:
        return not self._active and self.pending_count == 0

    @property
    def stats(self) -> LiveSchedulerStats:
        return LiveSchedulerStats(
            accepted=self._accepted,
            completed=self._completed,
            duplicates=self._duplicates,
            stale=self._stale,
            overflow=self._overflow,
            active=self.active_count,
            pending=self.pending_count,
            peak_pending_for_device=self._peak_pending_for_device,
        )

    def offer(self, envelope: LiveBatchEnvelope) -> LiveScheduleResult:
        key = envelope.device_key
        pending = self._pending[key]
        if envelope.session_id != self.session_id:
            self._stale += 1
            return LiveScheduleResult(
                False, "stale_session", envelope, None, len(pending)
            )

        sequence_key = (key, envelope.sequence)
        if sequence_key in self._seen:
            self._duplicates += 1
            return LiveScheduleResult(False, "duplicate", envelope, None, len(pending))

        # Mark every in-session sequence as seen, including overload rejects,
        # so a duplicate GUI delivery cannot bypass the queue cap later.
        self._seen.add(sequence_key)
        if key not in self._active:
            self._active[key] = envelope
            self._accepted += 1
            return LiveScheduleResult(True, "dispatched", envelope, envelope, 0)
        if (
            self.max_pending_per_device is not None
            and len(pending) >= self.max_pending_per_device
        ):
            self._overflow += 1
            return LiveScheduleResult(False, "queue_full", envelope, None, len(pending))

        pending.append(envelope)
        self._accepted += 1
        self._peak_pending_for_device = max(
            self._peak_pending_for_device,
            len(pending),
        )
        return LiveScheduleResult(True, "queued", envelope, None, len(pending))

    def complete(self, envelope: LiveBatchEnvelope) -> LiveBatchEnvelope | None:
        key = envelope.device_key
        active = self._active.get(key)
        if active != envelope:
            raise RuntimeError("Only the active live batch can be completed.")
        self._completed += 1
        pending = self._pending[key]
        if pending:
            next_envelope = pending.popleft()
            self._active[key] = next_envelope
            if not pending:
                self._pending.pop(key, None)
            return next_envelope
        self._active.pop(key, None)
        self._pending.pop(key, None)
        return None

    def active_for(self, source: Source, device_name: str | None) -> LiveBatchEnvelope | None:
        key = (source, device_name or f"<{source}>")
        return self._active.get(key)

    def cancel_all(self) -> tuple[LiveBatchEnvelope, ...]:
        cancelled = list(self._active.values())
        for pending in self._pending.values():
            cancelled.extend(pending)
        self._active.clear()
        self._pending.clear()
        return tuple(cancelled)


class LiveEchoGuard:
    """Conservatively detect system-audio leakage captured by a microphone.

    This is not acoustic echo cancellation. It only marks a self batch when a
    sufficiently long, energetic waveform is almost identical to a recent
    remote batch after allowing a small clock/acoustic lag and arbitrary gain.
    The caller decides whether to drop a marked batch.
    """

    def __init__(
        self,
        *,
        max_lag_seconds: float = 0.3,
        correlation_threshold: float = 0.92,
        energy_floor: float = 0.01,
        residual_ratio_threshold: float = 0.005,
        minimum_coverage_ratio: float = 0.995,
        min_compare_seconds: float = 0.4,
        lag_step_seconds: float = 0.01,
        retention_seconds: float = 5.0,
        max_compare_seconds: float = 3.0,
    ) -> None:
        if max_lag_seconds < 0:
            raise ValueError("max_lag_seconds cannot be negative.")
        if not 0.0 <= correlation_threshold <= 1.0:
            raise ValueError("correlation_threshold must be between 0 and 1.")
        if energy_floor < 0:
            raise ValueError("energy_floor cannot be negative.")
        if not 0.0 <= residual_ratio_threshold <= 1.0:
            raise ValueError("residual_ratio_threshold must be between 0 and 1.")
        if not 0.0 <= minimum_coverage_ratio <= 1.0:
            raise ValueError("minimum_coverage_ratio must be between 0 and 1.")
        if min_compare_seconds <= 0 or lag_step_seconds <= 0:
            raise ValueError("Echo comparison durations must be positive.")
        if retention_seconds <= 0 or max_compare_seconds <= 0:
            raise ValueError("Echo retention durations must be positive.")
        self.max_lag_seconds = max_lag_seconds
        self.correlation_threshold = correlation_threshold
        self.energy_floor = energy_floor
        self.residual_ratio_threshold = residual_ratio_threshold
        self.minimum_coverage_ratio = minimum_coverage_ratio
        self.min_compare_seconds = min_compare_seconds
        self.lag_step_seconds = lag_step_seconds
        self.retention_seconds = retention_seconds
        self.max_compare_seconds = max_compare_seconds
        self._remote_batches: deque[AudioBatch] = deque()
        self._lock = threading.RLock()

    def observe(self, batch: AudioBatch) -> LiveEchoDecision:
        if batch.source == "remote":
            return self.remember_remote(batch)
        return self.classify_self(batch)

    def remember_remote(self, batch: AudioBatch) -> LiveEchoDecision:
        if batch.source != "remote":
            raise ValueError("Only a remote batch can be an echo reference.")
        with self._lock:
            self._discard_old(batch.started_at)
            self._remote_batches.append(batch)
            return LiveEchoDecision(batch=batch, is_echo=False)

    def classify_self(self, batch: AudioBatch) -> LiveEchoDecision:
        if batch.source != "self":
            raise ValueError("Only a self batch can be classified as microphone echo.")
        with self._lock:
            self._discard_old(batch.started_at)
            return self._classify_self(batch)

    @property
    def remote_batch_count(self) -> int:
        with self._lock:
            return len(self._remote_batches)

    def clear(self) -> None:
        with self._lock:
            self._remote_batches.clear()

    def _discard_old(self, reference_time: float) -> None:
        cutoff = reference_time - self.retention_seconds - self.max_lag_seconds
        while self._remote_batches and self._remote_batches[0].ended_at < cutoff:
            self._remote_batches.popleft()

    def _classify_self(self, batch: AudioBatch) -> LiveEchoDecision:
        self_samples = _pcm16_samples(batch)
        minimum_samples = max(1, round(batch.sample_rate * self.min_compare_seconds))
        if self_samples.size < minimum_samples:
            return LiveEchoDecision(batch=batch, is_echo=False)

        best_correlation: float | None = None
        best_residual_ratio: float | None = None
        best_coverage_ratio: float | None = None
        best_lag: float | None = None
        best_remote: AudioBatch | None = None
        for remote in reversed(self._remote_batches):
            if remote.sample_rate != batch.sample_rate:
                continue
            remote_samples = _pcm16_samples(remote)
            if remote_samples.size < minimum_samples:
                continue
            correlation, residual_ratio, coverage_ratio, lag = self._best_correlation(
                batch,
                self_samples,
                remote,
                remote_samples,
                minimum_samples,
            )
            if correlation is None:
                continue
            if best_correlation is None or correlation > best_correlation:
                best_correlation = correlation
                best_residual_ratio = residual_ratio
                best_coverage_ratio = coverage_ratio
                best_lag = lag
                best_remote = remote

        is_echo = (
            best_correlation is not None
            and best_correlation >= self.correlation_threshold
            and best_residual_ratio is not None
            and best_residual_ratio <= self.residual_ratio_threshold
            and best_coverage_ratio is not None
            and best_coverage_ratio >= self.minimum_coverage_ratio
        )
        return LiveEchoDecision(
            batch=batch,
            is_echo=is_echo,
            correlation=best_correlation,
            residual_ratio=best_residual_ratio,
            coverage_ratio=best_coverage_ratio,
            lag_seconds=best_lag,
            remote_device_name=(
                best_remote.device_name if best_remote is not None else None
            ),
        )

    def _best_correlation(
        self,
        self_batch: AudioBatch,
        self_samples: np.ndarray,
        remote_batch: AudioBatch,
        remote_samples: np.ndarray,
        minimum_samples: int,
    ) -> tuple[float | None, float | None, float | None, float | None]:
        rate = self_batch.sample_rate
        step_count = int(self.max_lag_seconds / self.lag_step_seconds)
        candidate_lags = [
            step * self.lag_step_seconds
            for step in range(-step_count, step_count + 1)
        ]
        if self.max_lag_seconds and (
            not candidate_lags
            or candidate_lags[-1] < self.max_lag_seconds
        ):
            candidate_lags.extend(
                [-self.max_lag_seconds, self.max_lag_seconds]
            )
        # Batch clocks and independent VAD pre-rolls are not quantized to the
        # coarse lag grid.  Full digital duplicates commonly align at either
        # their start or end boundary, so always inspect those exact offsets.
        # This deliberately remains a near-exact deduplicator, not an AEC.
        boundary_lags = (
            self_batch.started_at - remote_batch.started_at,
            self_batch.ended_at - remote_batch.ended_at,
        )
        candidate_lags.extend(
            lag
            for lag in boundary_lags
            if abs(lag) <= self.max_lag_seconds
        )
        candidate_lags = sorted(set(candidate_lags))

        best: float | None = None
        best_residual_ratio: float | None = None
        best_coverage_ratio: float | None = None
        best_lag: float | None = None
        max_samples = max(1, round(rate * self.max_compare_seconds))
        for lag in candidate_lags:
            # A positive lag means the microphone receives remote(t-lag).
            common_start = max(
                self_batch.started_at,
                remote_batch.started_at + lag,
            )
            common_end = min(
                self_batch.ended_at,
                remote_batch.ended_at + lag,
            )
            if common_end <= common_start:
                continue
            self_start = round((common_start - self_batch.started_at) * rate)
            remote_start = round(
                (common_start - lag - remote_batch.started_at) * rate
            )
            available = min(
                self_samples.size - self_start,
                remote_samples.size - remote_start,
                round((common_end - common_start) * rate),
            )
            if available < minimum_samples:
                continue
            coverage_ratio = min(1.0, available / max(1, self_samples.size))
            if available > max_samples:
                # Inspect the whole overlap rather than only its first few
                # seconds.  Otherwise an echo-only prefix can hide genuine
                # local speech later in the same microphone batch and cause
                # the entire batch to be discarded.
                offsets = np.linspace(
                    0,
                    available - 1,
                    num=max_samples,
                    dtype=np.int64,
                )
                own = self_samples[self_start + offsets]
                reference = remote_samples[remote_start + offsets]
            else:
                own = self_samples[self_start : self_start + available]
                reference = remote_samples[remote_start : remote_start + available]
            match = _normalized_pcm_match(
                own,
                reference,
                energy_floor=self.energy_floor,
            )
            if match is None:
                continue
            correlation, residual_ratio = match
            if best is None or correlation > best:
                best = correlation
                best_residual_ratio = residual_ratio
                best_coverage_ratio = coverage_ratio
                best_lag = lag
        return best, best_residual_ratio, best_coverage_ratio, best_lag


def _pcm16_samples(batch: AudioBatch) -> np.ndarray:
    usable_bytes = len(batch.pcm_bytes) - (len(batch.pcm_bytes) % 2)
    if usable_bytes <= 0:
        return np.empty((0,), dtype=np.float64)
    return np.frombuffer(batch.pcm_bytes[:usable_bytes], dtype="<i2").astype(
        np.float64,
        copy=False,
    )


def _normalized_pcm_match(
    left: np.ndarray,
    right: np.ndarray,
    *,
    energy_floor: float,
) -> tuple[float, float] | None:
    count = min(left.size, right.size)
    if count <= 0:
        return None
    first = left[:count]
    second = right[:count]
    first_rms = float(np.sqrt(np.mean(np.square(first)))) / 32768.0
    second_rms = float(np.sqrt(np.mean(np.square(second)))) / 32768.0
    if first_rms < energy_floor or second_rms < energy_floor:
        return None
    first = first - float(np.mean(first))
    second = second - float(np.mean(second))
    denominator = float(np.linalg.norm(first) * np.linalg.norm(second))
    if denominator <= 0.0:
        return None
    dot = float(np.dot(first, second))
    correlation = min(1.0, abs(dot / denominator))
    reference_energy = float(np.dot(second, second))
    own_norm = float(np.linalg.norm(first))
    if reference_energy <= 0.0 or own_norm <= 0.0:
        return None
    gain = dot / reference_energy
    residual_ratio = min(
        1.0,
        float(np.linalg.norm(first - gain * second)) / own_norm,
    )
    return correlation, residual_ratio
