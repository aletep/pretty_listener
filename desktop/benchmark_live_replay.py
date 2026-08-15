from __future__ import annotations

import argparse
import heapq
import hashlib
import json
import math
import statistics
import struct
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Sequence

from .config import FRAME_MS, SAMPLE_RATE, SAMPLE_WIDTH_BYTES, SILENCE_END_MS
from .live_session import BoundedLiveBatchScheduler, LiveBatchEnvelope, LiveEchoGuard
from .models import AudioBatch, Source
from .segmentation import AudioSegmenter, SegmenterConfig, SpeechDecision


BENCHMARK_SCHEMA_VERSION = 4
DEFAULT_MODEL_FIXED_SECONDS = 0.35
DEFAULT_MODEL_RTF = 0.30
SLOW_MODEL_FIXED_SECONDS = 4.00
SLOW_MODEL_RTF = 1.25
SOURCE_FILES = (
    "audio.py",
    "audio_macos.py",
    "config.py",
    "segmentation.py",
    "transcription.py",
    "parakeet_transcription.py",
    "ui.py",
    "app.py",
    "models.py",
    "runtime.py",
    "settings.py",
    "live_session.py",
)
EXECUTED_MODULE_FILES = (
    "config.py",
    "segmentation.py",
    "models.py",
    "live_session.py",
)
RELATED_PRODUCTION_SOURCE_FILES = tuple(
    filename for filename in SOURCE_FILES if filename not in EXECUTED_MODULE_FILES
)
FROZEN_PRE_CHANGE_SOURCE_HASHES: dict[str, str | None] = {
    "app.py": "3aec4c40a34317f5b9b0ebf713c9636eedd7e849fd662ec74c6515ac7218b660",
    "audio.py": "de9d1d4729d97b6e217fabff410d93bc460f82bb4184b957fbb8df36cbd4f813",
    "audio_macos.py": "a290b4986be9b585eed61af903a1d8a55eb1274004139dde6b5b78f165d0075f",
    "config.py": "40fac9b1f4834ce672931c644d6a38b990b283750a9207fe77295b6a1ef9d47a",
    "models.py": "64821beabcbf0ece614477742342c957643fa89d39ec01a1432ffd8fd818c0c5",
    "parakeet_transcription.py": "7733811b97382b03be06df30c05a60adf57ded75870f8e3522f0903a97f8d325",
    "runtime.py": "9c2e9e61dad03f0c62c333c5da0460c8bb8259e2d24be6d416267990a33203dc",
    "settings.py": None,
    "live_session.py": None,
    "segmentation.py": "78bc82c309b19dddcda6922041dd71005f9469047c628834c80a818c7f23a605",
    "transcription.py": "3082692f07e179807a716ee09f66349877cac716cf04032034ac7f7d32c95fe4",
    "ui.py": "85e622b98c5fe92ecc38134874b5b6127276769d85c5096d6ae5debd867f0f65",
}
FROZEN_PRE_CHANGE_SOURCE_NOTES = {
    "audio_macos.py": "unchanged at freeze time; digest taken from repository HEAD",
    "live_session.py": "absent before the live refactor",
    "settings.py": "hash was not captured before the live refactor",
}
STOP_BEHAVIOR_FORCE_CLEAR = "current_force_clear"
STOP_BEHAVIOR_DRAIN_FLUSH = "drain_flush"
DEVICE_POLICY_ALL = "all"
DEVICE_POLICY_PRIMARY_PAIR = "primary_pair"


@dataclass(frozen=True)
class ReferenceEvent:
    event_id: str
    source: Source
    started_at: float
    ended_at: float
    words: tuple[str, ...]


@dataclass(frozen=True)
class CapturedEvent:
    event_id: str
    source: Source
    device_name: str
    started_at: float
    ended_at: float


@dataclass(frozen=True)
class ReplayScenario:
    name: str
    duration_seconds: float
    references: tuple[ReferenceEvent, ...]
    captures: tuple[CapturedEvent, ...]
    tail_event_ids: frozenset[str] = frozenset()
    slow_transcriber: bool = False
    stop_at_end: bool = False
    stress_only: bool = False
    description: str = ""


@dataclass(frozen=True)
class ReplayPolicy:
    silence_end_ms: int = SILENCE_END_MS
    workers: int = 1
    stop_behavior: str = STOP_BEHAVIOR_FORCE_CLEAR
    device_policy: str = DEVICE_POLICY_ALL
    echo_deduplication: bool = False
    max_pending_batches: int | None = None

    def validate(self) -> None:
        if self.silence_end_ms <= 0:
            raise ValueError("silence_end_ms must be positive")
        if self.workers <= 0:
            raise ValueError("workers must be positive")
        if self.stop_behavior not in {
            STOP_BEHAVIOR_FORCE_CLEAR,
            STOP_BEHAVIOR_DRAIN_FLUSH,
        }:
            raise ValueError(f"Unknown stop behavior: {self.stop_behavior}")
        if self.device_policy not in {DEVICE_POLICY_ALL, DEVICE_POLICY_PRIMARY_PAIR}:
            raise ValueError(f"Unknown device policy: {self.device_policy}")
        if self.max_pending_batches is not None and self.max_pending_batches < 0:
            raise ValueError("max_pending_batches cannot be negative")


@dataclass(frozen=True)
class BatchObservation:
    batch: AudioBatch
    emitted_at: float
    event_ids: tuple[str, ...]


@dataclass(frozen=True)
class CompletedBatch:
    observation: BatchObservation
    started_processing_at: float
    completed_at: float
    queue_depth_at_submit: int
    queue_wait_seconds: float
    processing_seconds: float
    rtf: float


@dataclass(frozen=True)
class HypothesisEvent:
    event_id: str
    source: Source
    device_name: str
    words: tuple[str, ...]
    completed_at: float


@dataclass(frozen=True)
class SchedulerSimulation:
    completions: tuple[CompletedBatch, ...]
    dropped: tuple[BatchObservation, ...]
    echo_suppressed: tuple[BatchObservation, ...]
    backlog_before_submit: tuple[int, ...]
    peak_backlog: int
    peak_pending_per_device: int


class DeterministicEnergyDetector:
    """A dependency-free VAD used to replay exact speech/silence schedules."""

    def __init__(self, threshold: float = 0.02) -> None:
        self.threshold = threshold

    def process_frame(
        self,
        frame: bytes,
        sample_rate: int,
        sample_width_bytes: int,
    ) -> SpeechDecision:
        del sample_rate
        if sample_width_bytes != 2:
            raise ValueError("The deterministic replay detector expects signed 16-bit PCM.")
        if not frame:
            rms = 0.0
        else:
            samples = struct.unpack(f"<{len(frame) // 2}h", frame)
            rms = math.sqrt(sum(value * value for value in samples) / len(samples)) / 32768.0
        voiced = rms >= self.threshold
        return SpeechDecision(
            is_speech=voiced,
            speech_probability=1.0 if voiced else 0.0,
            rms_level=rms,
        )


def build_replay_scenarios() -> tuple[ReplayScenario, ...]:
    def ref(
        event_id: str,
        source: Source,
        started_at: float,
        ended_at: float,
        *words: str,
    ) -> ReferenceEvent:
        return ReferenceEvent(event_id, source, started_at, ended_at, tuple(words))

    def capture(
        event: ReferenceEvent,
        device_name: str,
        *,
        source: Source | None = None,
        started_at: float | None = None,
        ended_at: float | None = None,
    ) -> CapturedEvent:
        return CapturedEvent(
            event_id=event.event_id,
            source=source or event.source,
            device_name=device_name,
            started_at=event.started_at if started_at is None else started_at,
            ended_at=event.ended_at if ended_at is None else ended_at,
        )

    self_one = ref("self_only_1", "self", 0.60, 1.50, "alpha", "bravo")
    remote_one = ref("remote_only_1", "remote", 0.60, 1.60, "charlie", "delta")

    alternating = (
        ref("alternating_1", "self", 0.60, 1.20, "echo"),
        ref("alternating_2", "remote", 1.60, 2.20, "foxtrot"),
        ref("alternating_3", "self", 2.70, 3.30, "golf"),
        ref("alternating_4", "remote", 3.80, 4.40, "hotel"),
    )
    overlap = (
        ref("overlap_1", "self", 0.60, 1.90, "india", "juliet"),
        ref("overlap_2", "remote", 1.00, 2.30, "kilo", "lima"),
    )

    pause_starts = [0.60]
    pauses = (0.60, 1.10, 1.60, 3.20)
    speech_seconds = 0.48
    for pause in pauses:
        pause_starts.append(pause_starts[-1] + speech_seconds + pause)
    pause_refs = tuple(
        ref(
            f"pause_{index + 1}",
            "self",
            started_at,
            started_at + speech_seconds,
            f"pauseword{index + 1}",
        )
        for index, started_at in enumerate(pause_starts)
    )

    # Keep the waveform edges away from a frame boundary. The microphone copy
    # is shifted by exactly 120 ms, so both captures contain the same samples
    # while still exercising the echo guard's lag search.
    echo_remote = ref("echo_remote_1", "remote", 0.605, 1.805, "mike", "november")
    echo_self = ref("echo_self_1", "self", 4.00, 4.80, "oscar")

    duplicate_self = ref("duplicate_self_1", "self", 0.60, 1.60, "papa", "quebec")
    duplicate_remote = ref(
        "duplicate_remote_1", "remote", 2.00, 3.00, "romeo", "sierra"
    )

    tail = ref("tail_1", "self", 0.60, 1.92, "tango", "uniform")

    normal_load_refs = tuple(
        ref(
            f"normal_load_{index + 1}",
            "self" if index % 2 == 0 else "remote",
            0.60 + (index * 1.80),
            1.05 + (index * 1.80),
            f"normalword{index + 1}",
        )
        for index in range(6)
    )
    backlog_refs = tuple(
        ref(
            f"backlog_{index + 1}",
            "self" if index % 2 == 0 else "remote",
            0.60 + (index * 1.80),
            1.05 + (index * 1.80),
            f"queueword{index + 1}",
        )
        for index in range(10)
    )

    return (
        ReplayScenario(
            "self_only",
            5.20,
            (self_one,),
            (capture(self_one, "mic-primary"),),
            description="One local microphone utterance followed by enough silence to endpoint.",
        ),
        ReplayScenario(
            "remote_only",
            5.30,
            (remote_one,),
            (capture(remote_one, "speaker-monitor"),),
            description="One system-loopback utterance.",
        ),
        ReplayScenario(
            "alternating_self_remote",
            8.00,
            alternating,
            tuple(
                capture(event, "mic-primary" if event.source == "self" else "speaker-monitor")
                for event in alternating
            ),
            description="Alternating local and remote speech on independent capture streams.",
        ),
        ReplayScenario(
            "simultaneous_overlap",
            5.70,
            overlap,
            (
                capture(overlap[0], "mic-primary"),
                capture(overlap[1], "speaker-monitor"),
            ),
            description="Local and remote participants speak at the same time.",
        ),
        ReplayScenario(
            "pause_sweep_0_6_1_1_1_6_3_2",
            pause_refs[-1].ended_at + 3.40,
            pause_refs,
            tuple(capture(event, "mic-primary") for event in pause_refs),
            description="Five phrases separated by 0.6, 1.1, 1.6 and 3.2 seconds.",
        ),
        ReplayScenario(
            "remote_echo_into_mic",
            8.20,
            (echo_remote, echo_self),
            (
                capture(echo_remote, "speaker-monitor"),
                capture(
                    echo_remote,
                    "mic-primary",
                    source="self",
                    started_at=0.725,
                    ended_at=1.925,
                ),
                capture(echo_self, "mic-primary"),
            ),
            description="Remote speech leaks into the microphone before a real local reply.",
        ),
        ReplayScenario(
            "duplicate_devices",
            6.50,
            (duplicate_self, duplicate_remote),
            (
                capture(duplicate_self, "mic-primary"),
                capture(duplicate_self, "mic-webcam"),
                capture(duplicate_remote, "speaker-monitor"),
                capture(duplicate_remote, "hdmi-monitor"),
            ),
            description="Two microphones and two loopbacks capture the same logical speech.",
        ),
        ReplayScenario(
            "stop_tail_flush",
            2.10,
            (tail,),
            (capture(tail, "mic-primary"),),
            tail_event_ids=frozenset({tail.event_id}),
            stop_at_end=True,
            description="Listening stops before the silence endpoint can fire.",
        ),
        ReplayScenario(
            "normal_transcriber_load",
            normal_load_refs[-1].ended_at + 3.40,
            normal_load_refs,
            tuple(
                capture(
                    event,
                    "mic-primary" if event.source == "self" else "speaker-monitor",
                )
                for event in normal_load_refs
            ),
            description=(
                "Six rapid primary mic/monitor batches that a normal virtual "
                "transcriber completes without overflow."
            ),
        ),
        ReplayScenario(
            "slow_transcriber_backlog",
            backlog_refs[-1].ended_at + 3.40,
            backlog_refs,
            tuple(
                capture(
                    event,
                    "mic-primary" if event.source == "self" else "speaker-monitor",
                )
                for event in backlog_refs
            ),
            slow_transcriber=True,
            stress_only=True,
            description=(
                "Ten rapid batches from one primary mic and one primary monitor "
                "submit work to one deliberately slow worker."
            ),
        ),
    )


def replay_scenario(
    scenario: ReplayScenario,
    *,
    silence_end_ms: int = SILENCE_END_MS,
    frame_ms: int = FRAME_MS,
    sample_rate: int = SAMPLE_RATE,
    device_policy: str = DEVICE_POLICY_ALL,
) -> tuple[BatchObservation, ...]:
    config = SegmenterConfig(
        sample_rate=sample_rate,
        frame_ms=frame_ms,
        sample_width_bytes=SAMPLE_WIDTH_BYTES,
        silence_end_ms=silence_end_ms,
    )
    tracks: dict[tuple[Source, str], list[CapturedEvent]] = {}
    for captured in _captures_for_device_policy(scenario.captures, device_policy):
        tracks.setdefault((captured.source, captured.device_name), []).append(captured)

    observations: list[BatchObservation] = []
    for (source, device_name), events in sorted(tracks.items()):
        segmenter = AudioSegmenter(
            source=source,
            device_name=device_name,
            speech_detector=DeterministicEnergyDetector(),
            config=config,
        )
        frame_count = int(math.ceil(scenario.duration_seconds / config.frame_seconds))
        for frame_index in range(frame_count):
            started_at = frame_index * config.frame_seconds
            batch = segmenter.process_frame(
                _pcm_frame(config, started_at=started_at, events=events),
                started_at,
            )
            if batch is not None:
                observations.append(_observe_batch(batch, events))
        flushed = segmenter.flush(scenario.duration_seconds)
        if flushed is not None:
            observations.append(_observe_batch(flushed, events))
    return tuple(
        sorted(
            observations,
            key=lambda item: (
                item.emitted_at,
                item.batch.source,
                item.batch.device_name or "",
            ),
        )
    )


def _captures_for_device_policy(
    captures: Sequence[CapturedEvent],
    device_policy: str,
) -> tuple[CapturedEvent, ...]:
    if device_policy == DEVICE_POLICY_ALL:
        return tuple(captures)
    if device_policy != DEVICE_POLICY_PRIMARY_PAIR:
        raise ValueError(f"Unknown device policy: {device_policy}")
    selected_devices: set[tuple[Source, str]] = set()
    for source, preferred_name in (
        ("self", "mic-primary"),
        ("remote", "speaker-monitor"),
    ):
        names = sorted({item.device_name for item in captures if item.source == source})
        if not names:
            continue
        selected_devices.add(
            (source, preferred_name if preferred_name in names else names[0])
        )
    return tuple(
        item for item in captures if (item.source, item.device_name) in selected_devices
    )


def _pcm_frame(
    config: SegmenterConfig,
    *,
    started_at: float,
    events: Sequence[CapturedEvent],
) -> bytes:
    """Build deterministic, event-specific PCM for one replay frame.

    Captures with the same event id receive the same local waveform even when
    shifted in time, which gives the echo scenario a real delayed copy. Other
    event ids receive decorrelated waveforms instead of the old shared constant
    tone, so simultaneous speakers cannot look identical to the echo guard.
    """

    sample_count = config.frame_bytes // config.sample_width_bytes
    frame_start_sample = round(started_at * config.sample_rate)
    active: list[tuple[int, int, int]] = []
    for event in events:
        event_start = round(event.started_at * config.sample_rate)
        event_end = round(event.ended_at * config.sample_rate)
        if (
            event_start < frame_start_sample + sample_count
            and event_end > frame_start_sample
        ):
            seed = int.from_bytes(
                hashlib.sha256(event.event_id.encode("utf-8")).digest()[:4],
                "little",
            )
            active.append((event_start, event_end, seed))
    if not active:
        return bytes(config.frame_bytes)

    samples: list[int] = []
    for offset in range(sample_count):
        absolute_sample = frame_start_sample + offset
        value = 0
        for event_start, event_end, seed in active:
            if event_start <= absolute_sample < event_end:
                value += _deterministic_voice_sample(
                    seed,
                    absolute_sample - event_start,
                )
        samples.append(max(-24_000, min(24_000, value)))
    return struct.pack(f"<{sample_count}h", *samples)


def _deterministic_voice_sample(seed: int, sample_index: int) -> int:
    """Return seekable pseudo-noise without mutable PRNG state."""

    value = (seed + (sample_index * 0x9E3779B1)) & 0xFFFFFFFF
    value ^= value >> 16
    value = (value * 0x85EBCA6B) & 0xFFFFFFFF
    value ^= value >> 13
    value = (value * 0xC2B2AE35) & 0xFFFFFFFF
    value ^= value >> 16
    return ((value & 0xFFFF) - 32_768) // 4


def _observe_batch(
    batch: AudioBatch,
    events: Sequence[CapturedEvent],
) -> BatchObservation:
    event_ids = tuple(
        event.event_id
        for event in sorted(events, key=lambda item: (item.started_at, item.event_id))
        if event.started_at < batch.ended_at and event.ended_at > batch.started_at
    )
    return BatchObservation(
        batch=batch,
        emitted_at=batch.ended_at,
        event_ids=event_ids,
    )


def simulate_transcriber(
    observations: Sequence[BatchObservation],
    *,
    workers: int = 1,
    fixed_seconds: float = DEFAULT_MODEL_FIXED_SECONDS,
    model_rtf: float = DEFAULT_MODEL_RTF,
    max_pending_batches: int | None = None,
    echo_deduplication: bool = False,
) -> SchedulerSimulation:
    if workers <= 0:
        raise ValueError("workers must be positive")
    if max_pending_batches is not None and max_pending_batches < 0:
        raise ValueError("max_pending_batches cannot be negative")

    scheduler = (
        BoundedLiveBatchScheduler(
            "benchmark-session",
            max_pending_per_device=max_pending_batches,
        )
        if max_pending_batches is not None
        else None
    )
    sequence_by_device: dict[tuple[Source, str], int] = defaultdict(int)
    observation_by_envelope_id: dict[int, BatchObservation] = {}
    depth_at_capture: dict[int, int] = {}
    service_queue: deque[
        tuple[LiveBatchEnvelope | None, BatchObservation, int]
    ] = deque()
    running: list[
        tuple[
            float,
            int,
            LiveBatchEnvelope | None,
            BatchObservation,
            float,
            float,
            int,
        ]
    ] = []
    completions: list[CompletedBatch] = []
    dropped: list[BatchObservation] = []
    echo_suppressed: list[BatchObservation] = []
    backlog_before_submit: list[int] = []
    heap_sequence = 0
    peak_backlog = 0
    echo_guard = LiveEchoGuard() if echo_deduplication else None

    def outstanding() -> int:
        if scheduler is not None:
            return scheduler.active_count + scheduler.pending_count
        return len(service_queue) + len(running)

    def start_available(now: float) -> None:
        nonlocal heap_sequence
        while service_queue and len(running) < workers:
            envelope, observation, captured_depth = service_queue.popleft()
            audio_seconds = max(0.0, observation.batch.duration_ms / 1000.0)
            processing_seconds = max(0.0, fixed_seconds + (model_rtf * audio_seconds))
            completed_at = now + processing_seconds
            heap_sequence += 1
            heapq.heappush(
                running,
                (
                    completed_at,
                    heap_sequence,
                    envelope,
                    observation,
                    now,
                    processing_seconds,
                    captured_depth,
                ),
            )

    def dispatch(
        envelope: LiveBatchEnvelope | None,
        observation: BatchObservation,
        now: float,
        captured_depth: int,
    ) -> None:
        service_queue.append((envelope, observation, captured_depth))
        start_available(now)

    def finish_one() -> float:
        (
            completed_at,
            _,
            envelope,
            observation,
            processing_started,
            processing_seconds,
            captured_depth,
        ) = heapq.heappop(running)
        audio_seconds = max(0.0, observation.batch.duration_ms / 1000.0)
        completions.append(
            CompletedBatch(
                observation=observation,
                started_processing_at=processing_started,
                completed_at=completed_at,
                queue_depth_at_submit=captured_depth,
                queue_wait_seconds=processing_started - observation.emitted_at,
                processing_seconds=processing_seconds,
                rtf=(processing_seconds / audio_seconds) if audio_seconds else 0.0,
            )
        )
        if scheduler is not None:
            if envelope is None:
                raise RuntimeError("Bounded replay lost its live envelope.")
            next_envelope = scheduler.complete(envelope)
            if next_envelope is not None:
                next_observation = observation_by_envelope_id[id(next_envelope)]
                dispatch(
                    next_envelope,
                    next_observation,
                    completed_at,
                    depth_at_capture[id(next_envelope)],
                )
        start_available(completed_at)
        return completed_at

    for observation in observations:
        arrival = observation.emitted_at
        while running and running[0][0] <= arrival:
            finish_one()
        if echo_guard is not None and observation.batch.source == "self":
            if echo_guard.classify_self(observation.batch).should_drop:
                echo_suppressed.append(observation)
                continue
        captured_depth = outstanding()
        backlog_before_submit.append(captured_depth)
        if scheduler is None:
            dispatch(None, observation, arrival, captured_depth)
            accepted = True
        else:
            key = (
                observation.batch.source,
                observation.batch.device_name or f"<{observation.batch.source}>",
            )
            sequence_by_device[key] += 1
            envelope = LiveBatchEnvelope(
                session_id=scheduler.session_id,
                sequence=sequence_by_device[key],
                batch=observation.batch,
                captured_at=arrival,
            )
            observation_by_envelope_id[id(envelope)] = observation
            depth_at_capture[id(envelope)] = captured_depth
            decision = scheduler.offer(envelope)
            accepted = decision.accepted
            if not decision.accepted:
                dropped.append(observation)
            elif decision.dispatch is not None:
                dispatch(
                    decision.dispatch,
                    observation,
                    arrival,
                    captured_depth,
                )
        if (
            accepted
            and echo_guard is not None
            and observation.batch.source == "remote"
        ):
            echo_guard.remember_remote(observation.batch)
        peak_backlog = max(peak_backlog, outstanding())

    while running:
        finish_one()

    return SchedulerSimulation(
        completions=tuple(sorted(completions, key=lambda item: item.completed_at)),
        dropped=tuple(dropped),
        echo_suppressed=tuple(echo_suppressed),
        backlog_before_submit=tuple(backlog_before_submit),
        peak_backlog=peak_backlog,
        peak_pending_per_device=(
            scheduler.stats.peak_pending_for_device if scheduler is not None else 0
        ),
    )


def evaluate_scenario(
    scenario: ReplayScenario,
    *,
    policy: ReplayPolicy | None = None,
    silence_end_ms: int | None = None,
    workers: int | None = None,
) -> dict[str, object]:
    if policy is None:
        policy = ReplayPolicy(
            silence_end_ms=SILENCE_END_MS if silence_end_ms is None else silence_end_ms,
            workers=1 if workers is None else workers,
        )
    policy.validate()
    selected_captures = _captures_for_device_policy(
        scenario.captures,
        policy.device_policy,
    )
    selected_event_ids = {item.event_id for item in selected_captures}
    effective_references = tuple(
        item for item in scenario.references if item.event_id in selected_event_ids
    )
    captured_observations = replay_scenario(
        scenario,
        silence_end_ms=policy.silence_end_ms,
        device_policy=policy.device_policy,
    )
    simulation = simulate_transcriber(
        captured_observations,
        workers=policy.workers,
        fixed_seconds=(
            SLOW_MODEL_FIXED_SECONDS
            if scenario.slow_transcriber
            else DEFAULT_MODEL_FIXED_SECONDS
        ),
        model_rtf=SLOW_MODEL_RTF if scenario.slow_transcriber else DEFAULT_MODEL_RTF,
        max_pending_batches=policy.max_pending_batches,
        echo_deduplication=policy.echo_deduplication,
    )
    completions = simulation.completions
    dropped_backpressure = simulation.dropped
    echo_suppressed = simulation.echo_suppressed
    dropped_on_stop: tuple[CompletedBatch, ...] = ()
    if scenario.stop_at_end and policy.stop_behavior == STOP_BEHAVIOR_FORCE_CLEAR:
        dropped_on_stop = tuple(
            item for item in completions if item.completed_at > scenario.duration_seconds
        )
        completions = tuple(
            item for item in completions if item.completed_at <= scenario.duration_seconds
        )
    references = {event.event_id: event for event in effective_references}
    captures_by_track: dict[tuple[str, Source, str], CapturedEvent] = {
        (event.event_id, event.source, event.device_name): event
        for event in scenario.captures
    }
    hypotheses: list[HypothesisEvent] = []
    endpoint_latencies: list[float] = []
    for observation in captured_observations:
        covered = [
            captures_by_track[
                (
                    event_id,
                    observation.batch.source,
                    observation.batch.device_name or "",
                )
            ]
            for event_id in observation.event_ids
            if (
                event_id,
                observation.batch.source,
                observation.batch.device_name or "",
            )
            in captures_by_track
        ]
        if covered:
            endpoint_latencies.append(
                max(0.0, observation.emitted_at - max(item.ended_at for item in covered))
            )
    completion_for_event: dict[str, list[float]] = {}
    for completed in completions:
        observation = completed.observation
        for event_id in observation.event_ids:
            reference = references[event_id]
            hypotheses.append(
                HypothesisEvent(
                    event_id=event_id,
                    source=observation.batch.source,
                    device_name=observation.batch.device_name or "",
                    words=reference.words,
                    completed_at=completed.completed_at,
                )
            )
            completion_for_event.setdefault(event_id, []).append(completed.completed_at)

    hypotheses.sort(
        key=lambda item: (
            item.completed_at,
            references[item.event_id].started_at,
            item.event_id,
        )
    )
    ordered_references = sorted(
        effective_references,
        key=lambda item: (item.started_at, item.source, item.event_id),
    )
    reference_words = [word for event in ordered_references for word in event.words]
    hypothesis_words = [word for event in hypotheses for word in event.words]
    errors = word_error_counts(reference_words, hypothesis_words)

    source_correct = sum(
        1 for item in hypotheses if item.source == references[item.event_id].source
    )
    source_confusions = len(hypotheses) - source_correct
    correctly_sourced_reference_ids = {
        item.event_id
        for item in hypotheses
        if item.source == references[item.event_id].source
    }
    seen_counts: dict[str, int] = {}
    for item in hypotheses:
        seen_counts[item.event_id] = seen_counts.get(item.event_id, 0) + 1
    duplicate_events = sum(max(0, count - 1) for count in seen_counts.values())
    retained_ids = set(seen_counts)
    missing_ids = [
        event.event_id
        for event in ordered_references
        if event.event_id not in retained_ids
    ]
    final_latencies = [
        min(completion_for_event[event.event_id]) - event.ended_at
        for event in ordered_references
        if completion_for_event.get(event.event_id)
    ]
    effective_tail_ids = scenario.tail_event_ids & selected_event_ids
    tail_retained = sum(1 for event_id in effective_tail_ids if event_id in retained_ids)

    return {
        "name": scenario.name,
        "description": scenario.description,
        "duration_seconds": _round(scenario.duration_seconds),
        "stress_only": scenario.stress_only,
        "reference_events": len(effective_references),
        "excluded_reference_events_by_device_policy": (
            len(scenario.references) - len(effective_references)
        ),
        "reference_words": len(reference_words),
        "hypothesis_events": len(hypotheses),
        "hypothesis_words": len(hypothesis_words),
        "batch_count": len(captured_observations),
        "offered_batch_count": len(captured_observations) - len(echo_suppressed),
        "scheduled_batch_count": (
            len(captured_observations)
            - len(echo_suppressed)
            - len(dropped_backpressure)
        ),
        "delivered_batch_count": len(completions),
        "batches": [
            {
                "source": item.batch.source,
                "device_name": item.batch.device_name,
                "started_at": _round(item.batch.started_at),
                "ended_at": _round(item.batch.ended_at),
                "duration_seconds": _round(item.batch.duration_ms / 1000.0),
                "event_ids": list(item.event_ids),
            }
            for item in captured_observations
        ],
        "endpoint_latency_seconds": distribution(endpoint_latencies),
        "final_latency_seconds": distribution(final_latencies),
        "processing_rtf": distribution([item.rtf for item in completions]),
        "queue_wait_seconds": distribution(
            [item.queue_wait_seconds for item in completions]
        ),
        "backlog_before_submit": distribution(simulation.backlog_before_submit),
        "peak_backlog": simulation.peak_backlog,
        "peak_pending_per_device": simulation.peak_pending_per_device,
        "dropped_batches": {
            "backpressure": len(dropped_backpressure),
            "stop_force_clear": len(dropped_on_stop),
            "echo_guard": len(echo_suppressed),
        },
        "structural_wer": {
            **errors,
            "wer_percent": _round(
                (
                    100.0
                    * (
                        errors["substitutions"]
                        + errors["deletions"]
                        + errors["insertions"]
                    )
                    / len(reference_words)
                )
                if reference_words
                else 0.0
            ),
            "scope": "oracle tokens; measures live ordering, loss and duplication, not acoustic ASR",
        },
        "acoustic_wer": {
            "status": "not_measured",
            "reason": "No frozen speech recordings with reference transcripts are stored in the repository.",
        },
        "source_attribution": {
            "correct_hypothesis_events": source_correct,
            "confused_hypothesis_events": source_confusions,
            "precision_percent": (
                _round(100.0 * source_correct / len(hypotheses))
                if hypotheses
                else None
            ),
            "covered_reference_events": len(retained_ids),
            "correctly_sourced_reference_events": len(
                correctly_sourced_reference_ids
            ),
            "coverage_percent": (
                _round(100.0 * len(retained_ids) / len(effective_references))
                if effective_references
                else None
            ),
            "recall_percent": (
                _round(
                    100.0
                    * len(correctly_sourced_reference_ids)
                    / len(effective_references)
                )
                if effective_references
                else None
            ),
        },
        "duplicate_events": duplicate_events,
        "duplicate_rate_percent": _round(
            100.0 * duplicate_events / len(hypotheses) if hypotheses else 0.0
        ),
        "missing_event_ids": missing_ids,
        "tail_events_expected": len(effective_tail_ids),
        "tail_events_retained": tail_retained,
        "tail_retention_percent": (
            _round(100.0 * tail_retained / len(effective_tail_ids))
            if effective_tail_ids
            else None
        ),
        "stop_lifecycle_evidence": (
            "modeled_policy_not_ui_replay" if scenario.stop_at_end else None
        ),
    }


def distribution(values: Iterable[float]) -> dict[str, float | int | None]:
    materialized = sorted(float(value) for value in values)
    if not materialized:
        return {"count": 0, "p50": None, "p95": None, "max": None, "mean": None}
    return {
        "count": len(materialized),
        "p50": _round(_percentile(materialized, 50.0)),
        "p95": _round(_percentile(materialized, 95.0)),
        "max": _round(max(materialized)),
        "mean": _round(statistics.fmean(materialized)),
    }


def _percentile(sorted_values: Sequence[float], percentile: float) -> float:
    if len(sorted_values) == 1:
        return sorted_values[0]
    position = (len(sorted_values) - 1) * percentile / 100.0
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return sorted_values[lower]
    weight = position - lower
    return (sorted_values[lower] * (1.0 - weight)) + (sorted_values[upper] * weight)


def word_error_counts(
    reference_words: Sequence[str],
    hypothesis_words: Sequence[str],
) -> dict[str, int]:
    # Each cell is (total errors, substitutions, deletions, insertions). The
    # tuple also supplies a stable tie-break for ambiguous alignments.
    rows: list[list[tuple[int, int, int, int]]] = [
        [(0, 0, 0, 0)] * (len(hypothesis_words) + 1)
        for _ in range(len(reference_words) + 1)
    ]
    for index in range(1, len(reference_words) + 1):
        rows[index][0] = (index, 0, index, 0)
    for index in range(1, len(hypothesis_words) + 1):
        rows[0][index] = (index, 0, 0, index)
    for ref_index, ref_word in enumerate(reference_words, start=1):
        for hyp_index, hyp_word in enumerate(hypothesis_words, start=1):
            if ref_word == hyp_word:
                rows[ref_index][hyp_index] = rows[ref_index - 1][hyp_index - 1]
                continue
            previous_sub = rows[ref_index - 1][hyp_index - 1]
            previous_del = rows[ref_index - 1][hyp_index]
            previous_ins = rows[ref_index][hyp_index - 1]
            candidates = (
                (
                    previous_sub[0] + 1,
                    previous_sub[1] + 1,
                    previous_sub[2],
                    previous_sub[3],
                ),
                (
                    previous_del[0] + 1,
                    previous_del[1],
                    previous_del[2] + 1,
                    previous_del[3],
                ),
                (
                    previous_ins[0] + 1,
                    previous_ins[1],
                    previous_ins[2],
                    previous_ins[3] + 1,
                ),
            )
            rows[ref_index][hyp_index] = min(candidates)
    _, substitutions, deletions, insertions = rows[-1][-1]
    return {
        "substitutions": substitutions,
        "deletions": deletions,
        "insertions": insertions,
    }


def build_report(
    *,
    silence_end_ms: int = SILENCE_END_MS,
    workers: int = 1,
    stop_behavior: str = STOP_BEHAVIOR_FORCE_CLEAR,
    device_policy: str = DEVICE_POLICY_ALL,
    echo_deduplication: bool = False,
    max_pending_batches: int | None = None,
    generated_at: str | None = None,
    report_label: str = "ad_hoc_policy_replay",
    comparison_reference_hashes: dict[str, str | None] | None = None,
    comparison_reference_notes: dict[str, str] | None = None,
) -> dict[str, object]:
    source_hashes = live_source_hashes()
    executed_module_hashes_at_start = {
        filename: source_hashes[filename] for filename in EXECUTED_MODULE_FILES
    }
    related_source_hashes_at_start = {
        filename: source_hashes[filename]
        for filename in RELATED_PRODUCTION_SOURCE_FILES
    }
    harness_hash = benchmark_harness_hash()
    policy = ReplayPolicy(
        silence_end_ms=silence_end_ms,
        workers=workers,
        stop_behavior=stop_behavior,
        device_policy=device_policy,
        echo_deduplication=echo_deduplication,
        max_pending_batches=max_pending_batches,
    )
    policy.validate()
    scenarios = [
        evaluate_scenario(
            scenario,
            policy=policy,
        )
        for scenario in build_replay_scenarios()
    ]
    if live_source_hashes() != source_hashes:
        raise RuntimeError("Live source files changed during deterministic replay.")
    if benchmark_harness_hash() != harness_hash:
        raise RuntimeError("Benchmark harness changed during deterministic replay.")
    acceptance = [item for item in scenarios if not item["stress_only"]]
    stress = [item for item in scenarios if item["stress_only"]]
    acceptance_summary = _aggregate_scenarios(acceptance)
    stress_summary = _aggregate_scenarios(stress)
    return {
        "schema_version": BENCHMARK_SCHEMA_VERSION,
        "benchmark": "deterministic_live_replay",
        "report_label": report_label,
        "generated_at": generated_at or datetime.now(timezone.utc).isoformat(),
        "generated_at_mode": (
            "explicit_reproducibility_value"
            if generated_at is not None
            else "wall_clock_utc"
        ),
        "production_parameters": {
            "silence_end_ms": silence_end_ms,
            "frame_ms": FRAME_MS,
            "sample_rate": SAMPLE_RATE,
            "workers": workers,
            "worker_policy": "explicit_virtual_workers",
            "runtime_user_settings_loaded": False,
            "virtual_transcriber": {
                "normal_fixed_seconds": DEFAULT_MODEL_FIXED_SECONDS,
                "normal_rtf": DEFAULT_MODEL_RTF,
                "stress_fixed_seconds": SLOW_MODEL_FIXED_SECONDS,
                "stress_rtf": SLOW_MODEL_RTF,
            },
            "capture_device_policy": (
                "all detected inputs and loopbacks"
                if device_policy == DEVICE_POLICY_ALL
                else "one primary input and one primary loopback"
            ),
            "device_policy": device_policy,
            "source_assignment": "capture device type (input=self, loopback=remote)",
            "cross_device_echo_cancellation": False,
            "cross_device_deduplication": echo_deduplication,
            "stop_behavior": stop_behavior,
            "scheduler": (
                "unbounded"
                if max_pending_batches is None
                else f"bounded_per_device:{max_pending_batches}_pending_plus_1_active"
            ),
        },
        "source_sha256": source_hashes,
        "executed_module_sha256": executed_module_hashes_at_start,
        "related_production_source_sha256": related_source_hashes_at_start,
        "harness_sha256": harness_hash,
        "source_hash_mode": "captured_current_worktree_files_at_run_time",
        "source_sha256_scope": (
            "compatibility union of executed_module_sha256 and "
            "related_production_source_sha256"
        ),
        "comparison_reference_sha256": (
            dict(comparison_reference_hashes)
            if comparison_reference_hashes is not None
            else None
        ),
        "comparison_reference_notes": dict(comparison_reference_notes or {}),
        "comparison_reference_mode": (
            "metadata_only_not_executed"
            if comparison_reference_hashes is not None
            else None
        ),
        "measurement_scope": {
            "deterministic": True,
            "provenance_guard": (
                "imported/executed modules, related production source files, and "
                "benchmark harness hashes verified unchanged during run"
            ),
            "uses_production_audio_segmenter": True,
            "uses_production_batch_scheduler": max_pending_batches is not None,
            "uses_production_echo_guard": echo_deduplication,
            "execution_engine": "current_worktree_imported_modules_at_run_time",
            "executed_module_files": list(EXECUTED_MODULE_FILES),
            "related_production_source_files_not_executed_by_replay": list(
                RELATED_PRODUCTION_SOURCE_FILES
            ),
            "comparison_reference_executed": (
                False if comparison_reference_hashes is not None else None
            ),
            "uses_real_capture_devices": False,
            "device_selection": (
                "modeled fixture filtering; platform device enumeration is not replayed"
            ),
            "uses_real_asr_model": False,
            "fixture_audio": (
                "event-specific deterministic PCM; the echo capture is an exact "
                "delayed waveform copy"
            ),
            "latency_clock": "virtual replay clock",
            "stop_lifecycle": "modeled policy; the GUI lifecycle is not replayed",
            "worker_count": "explicit benchmark input; runtime user settings are not loaded",
            "source_attribution": (
                "synthetic capture routing and exact-copy echo fixture; not an "
                "acoustic self/remote guarantee"
            ),
            "source_metric_definitions": {
                "precision": (
                    "correct-source hypothesis events / all hypothesis events"
                ),
                "recall": (
                    "reference events with at least one correct-source hypothesis / "
                    "effective reference events"
                ),
                "coverage": (
                    "reference events with at least one hypothesis / effective "
                    "reference events"
                ),
            },
            "reference_denominator": (
                "events available on selected fixture devices; events available only "
                "on filtered physical devices are excluded and counted separately"
            ),
            "aggregate_denominators": (
                "stress_only scenarios are excluded from acceptance summary and "
                "reported under summary.stress"
            ),
            "batch_count_definitions": {
                "batch_count": "captured segmenter output",
                "offered_batch_count": "after echo suppression, offered to scheduler",
                "scheduled_batch_count": "accepted by scheduler",
                "delivered_batch_count": "completed and retained after modeled stop",
            },
            "latency_denominators": {
                "endpoint": "captured batches with reference events",
                "final": "reference events with a delivered hypothesis",
                "processing_rtf_and_queue_wait": "delivered completed batches",
                "backlog_before_submit": "batches offered to the scheduler",
            },
            "structural_wer": "oracle tokens reveal ordering, loss and duplication only",
            "acoustic_wer": "not measured; frozen speech fixtures are absent",
        },
        "summary": {
            "scenario_count": len(scenarios),
            "total_batch_count": sum(int(item["batch_count"]) for item in scenarios),
            "acceptance_scenario_count": len(acceptance),
            **acceptance_summary,
            "stress": stress_summary,
        },
        "scenarios": scenarios,
    }


def _aggregate_scenarios(scenarios: Sequence[dict[str, object]]) -> dict[str, object]:
    endpoint_values = [
        item["endpoint_latency_seconds"]["p50"]
        for item in scenarios
        if item["endpoint_latency_seconds"]["p50"] is not None
    ]
    reference_words = sum(int(item["reference_words"]) for item in scenarios)
    totals = {
        key: sum(int(item["structural_wer"][key]) for item in scenarios)
        for key in ("substitutions", "deletions", "insertions")
    }
    hypotheses = sum(int(item["hypothesis_events"]) for item in scenarios)
    duplicates = sum(int(item["duplicate_events"]) for item in scenarios)
    correct_sources = sum(
        int(item["source_attribution"]["correct_hypothesis_events"])
        for item in scenarios
    )
    reference_events = sum(int(item["reference_events"]) for item in scenarios)
    covered_references = sum(
        int(item["source_attribution"]["covered_reference_events"])
        for item in scenarios
    )
    correctly_sourced_references = sum(
        int(item["source_attribution"]["correctly_sourced_reference_events"])
        for item in scenarios
    )
    return {
        "batch_count": sum(int(item["batch_count"]) for item in scenarios),
        "offered_batch_count": sum(
            int(item["offered_batch_count"]) for item in scenarios
        ),
        "scheduled_batch_count": sum(
            int(item["scheduled_batch_count"]) for item in scenarios
        ),
        "delivered_batch_count": sum(
            int(item["delivered_batch_count"]) for item in scenarios
        ),
        "endpoint_p50_of_scenario_p50_seconds": (
            _round(statistics.median(endpoint_values)) if endpoint_values else None
        ),
        "structural_wer": {
            **totals,
            "reference_words": reference_words,
            "wer_percent": _round(
                100.0 * sum(totals.values()) / reference_words
                if reference_words
                else 0.0
            ),
        },
        "duplicate_rate_percent": _round(
            100.0 * duplicates / hypotheses if hypotheses else 0.0
        ),
        "source_attribution_precision_percent": (
            _round(100.0 * correct_sources / hypotheses) if hypotheses else None
        ),
        "source_coverage_percent": (
            _round(100.0 * covered_references / reference_events)
            if reference_events
            else None
        ),
        "source_attribution_recall_percent": (
            _round(100.0 * correctly_sourced_references / reference_events)
            if reference_events
            else None
        ),
        "peak_backlog": max(
            (int(item["peak_backlog"]) for item in scenarios),
            default=0,
        ),
        "peak_pending_per_device": max(
            (int(item["peak_pending_per_device"]) for item in scenarios),
            default=0,
        ),
        "overflow_batches": sum(
            int(item["dropped_batches"]["backpressure"])
            for item in scenarios
        ),
    }


def live_source_hashes() -> dict[str, str | None]:
    """Hash the full provenance set, including files not executed by this replay."""

    return _source_hashes(SOURCE_FILES)


def executed_module_hashes() -> dict[str, str | None]:
    """Hash production modules imported and exercised by the replay harness."""

    return _source_hashes(EXECUTED_MODULE_FILES)


def related_production_source_hashes() -> dict[str, str | None]:
    """Hash related production files captured for context but not run by replay."""

    return _source_hashes(RELATED_PRODUCTION_SOURCE_FILES)


def benchmark_harness_hash() -> str:
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def _source_hashes(filenames: Iterable[str]) -> dict[str, str | None]:
    root = Path(__file__).resolve().parent
    result: dict[str, str | None] = {}
    for filename in filenames:
        path = root / filename
        result[filename] = (
            hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None
        )
    return result


def compact_report(report: dict[str, object]) -> dict[str, object]:
    """Return the stable, reviewable subset stored as a tracked fixture."""

    compact_scenarios: list[dict[str, object]] = []
    for scenario in report["scenarios"]:
        compact_scenarios.append(
            {
                key: scenario[key]
                for key in (
                    "name",
                    "stress_only",
                    "reference_events",
                    "reference_words",
                    "excluded_reference_events_by_device_policy",
                    "hypothesis_events",
                    "hypothesis_words",
                    "batch_count",
                    "offered_batch_count",
                    "scheduled_batch_count",
                    "delivered_batch_count",
                    "endpoint_latency_seconds",
                    "final_latency_seconds",
                    "processing_rtf",
                    "queue_wait_seconds",
                    "backlog_before_submit",
                    "peak_backlog",
                    "peak_pending_per_device",
                    "dropped_batches",
                    "structural_wer",
                    "acoustic_wer",
                    "source_attribution",
                    "duplicate_events",
                    "duplicate_rate_percent",
                    "missing_event_ids",
                    "tail_events_expected",
                    "tail_events_retained",
                    "tail_retention_percent",
                    "stop_lifecycle_evidence",
                )
            }
        )
    return {
        key: report[key]
        for key in (
            "schema_version",
            "benchmark",
            "report_label",
            "generated_at",
            "generated_at_mode",
            "production_parameters",
            "source_sha256",
            "executed_module_sha256",
            "related_production_source_sha256",
            "harness_sha256",
            "source_hash_mode",
            "source_sha256_scope",
            "comparison_reference_sha256",
            "comparison_reference_notes",
            "comparison_reference_mode",
            "measurement_scope",
            "summary",
        )
    } | {"scenarios": compact_scenarios}


def render_markdown(report: dict[str, object]) -> str:
    parameters = report["production_parameters"]
    summary = report["summary"]

    def percent(value: float | None) -> str:
        return "—" if value is None else f"{value:.2f}%"

    lines = [
        "# Live replay benchmark",
        "",
        f"Report: `{report['report_label']}`",
        "",
        f"Generated: `{report['generated_at']}`",
        f"Timestamp mode: `{report['generated_at_mode']}`",
        "",
        "This is a deterministic structural benchmark. It executes the production "
        "`AudioSegmenter`, but uses a synthetic speech/silence schedule and a virtual "
        "transcriber. It does not claim to measure acoustic ASR quality.",
        "",
        "## Configuration",
        "",
        f"- Silence endpoint: {parameters['silence_end_ms']} ms",
        f"- Frame: {parameters['frame_ms']} ms at {parameters['sample_rate']} Hz",
        f"- Explicit virtual ASR workers: {parameters['workers']}",
        "- Runtime user settings: not loaded; this is not a claim about the app's "
        "actual configured worker count",
        f"- Stop behavior: `{parameters['stop_behavior']}`",
        f"- Device policy: `{parameters['device_policy']}`",
        "- Device selection: modeled fixture filtering; platform enumeration is "
        "not replayed",
        f"- Scheduler: `{parameters['scheduler']}`",
        f"- Production bounded scheduler exercised: "
        f"`{report['measurement_scope']['uses_production_batch_scheduler']}`",
        f"- Echo deduplication: `{parameters['cross_device_deduplication']}`",
        f"- Production echo guard exercised: "
        f"`{report['measurement_scope']['uses_production_echo_guard']}`",
        "- Stop lifecycle: modeled policy; GUI lifecycle is not replayed",
        "- Acoustic WER: not measured (no frozen speech/reference assets in the repository)",
        "",
        "## Summary",
        "",
        "| Metric | Result |",
        "|---|---:|",
        f"| Scenarios | {summary['scenario_count']} |",
        f"| Acceptance scenarios | {summary['acceptance_scenario_count']} |",
        f"| Acceptance batches | {summary['batch_count']} |",
        f"| Offered after echo suppression | {summary['offered_batch_count']} |",
        f"| Scheduler-accepted batches | {summary['scheduled_batch_count']} |",
        f"| Delivered after modeled stop | {summary['delivered_batch_count']} |",
        f"| Endpoint macro median (median of scenario p50) | {summary['endpoint_p50_of_scenario_p50_seconds']:.3f} s |",
        f"| Structural WER | {summary['structural_wer']['wer_percent']:.2f}% |",
        f"| Duplicate rate | {summary['duplicate_rate_percent']:.2f}% |",
        f"| Source precision / recall / coverage | {percent(summary['source_attribution_precision_percent'])} / {percent(summary['source_attribution_recall_percent'])} / {percent(summary['source_coverage_percent'])} |",
        f"| Acceptance overflow | {summary['overflow_batches']} |",
        f"| Stress peak backlog | {summary['stress']['peak_backlog']} |",
        f"| Stress overflow | {summary['stress']['overflow_batches']} |",
        "",
        "## Scenarios",
        "",
        "| Scenario | Stress | Captured/offered/accepted/delivered | Endpoint p50/p95 | Final p50/p95 | RTF p50/p95 | Structural WER | Source P/R/C | Duplicates | Tail | Backlog p95/peak | Pending/device | Overflow | Echo drops |",
        "|---|:---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for scenario in report["scenarios"]:
        endpoint = scenario["endpoint_latency_seconds"]["p50"]
        endpoint_p95 = scenario["endpoint_latency_seconds"]["p95"]
        final_p50 = scenario["final_latency_seconds"]["p50"]
        final_p95 = scenario["final_latency_seconds"]["p95"]
        rtf_p50 = scenario["processing_rtf"]["p50"]
        rtf_p95 = scenario["processing_rtf"]["p95"]
        backlog_p95 = scenario["backlog_before_submit"]["p95"]
        tail = scenario["tail_retention_percent"]
        source = scenario["source_attribution"]
        lines.append(
            "| {name} | {stress} | {batches} | {endpoint} | {final_latency} | "
            "{rtf} | {wer:.2f}% | "
            "{source_precision}/{source_recall}/{source_coverage} | "
            "{duplicates:.2f}% | {tail} | "
            "{backlog} | {pending} | {overflow} | {echo_drops} |".format(
                name=scenario["name"],
                stress="yes" if scenario["stress_only"] else "no",
                batches=(
                    f"{scenario['batch_count']}/{scenario['offered_batch_count']}/"
                    f"{scenario['scheduled_batch_count']}/"
                    f"{scenario['delivered_batch_count']}"
                ),
                endpoint=(
                    "—"
                    if endpoint is None
                    else f"{endpoint:.3f}/{endpoint_p95:.3f} s"
                ),
                final_latency=(
                    "—"
                    if final_p50 is None
                    else f"{final_p50:.3f}/{final_p95:.3f} s"
                ),
                rtf=(
                    "—" if rtf_p50 is None else f"{rtf_p50:.3f}/{rtf_p95:.3f}"
                ),
                wer=scenario["structural_wer"]["wer_percent"],
                source_precision=percent(source["precision_percent"]),
                source_recall=percent(source["recall_percent"]),
                source_coverage=percent(source["coverage_percent"]),
                duplicates=scenario["duplicate_rate_percent"],
                tail="—" if tail is None else f"{tail:.1f}%",
                backlog=(
                    f"{backlog_p95:.2f}/{scenario['peak_backlog']}"
                    if backlog_p95 is not None
                    else f"—/{scenario['peak_backlog']}"
                ),
                pending=scenario["peak_pending_per_device"],
                overflow=scenario["dropped_batches"]["backpressure"],
                echo_drops=scenario["dropped_batches"].get("echo_guard", 0),
            )
        )
    lines.extend(
        [
            "",
            "## Interpretation",
            "",
            "Structural WER is calculated from oracle event tokens after the same batch "
            "ordering that the live UI observes. Errors therefore expose source reordering, "
            "duplicates and loss; they do not expose recognition mistakes.",
            "",
            "The slow-transcriber timings are virtual and deterministic. They make queue "
            "policy changes comparable without model downloads or machine-load noise.",
            "",
            "Stop-tail behavior is a modeled policy outcome, not a replay of the GUI "
            "lifecycle. Source metrics cover synthetic routing and one exact-copy echo "
            "fixture; they do not establish acoustic self/remote separation.",
            "",
            "## Replay-executed production module hashes",
            "",
            f"Hash mode: `{report['source_hash_mode']}`",
            "",
            f"Harness: `{report['harness_sha256']}`",
            "",
        ]
    )
    for filename, digest in report["executed_module_sha256"].items():
        lines.append(f"- `{filename}`: `{digest}`")
    lines.extend(
        [
            "",
            "## Related production source hashes",
            "",
            "These current-worktree files are captured for provenance context but are "
            "not executed by this replay harness.",
            "",
        ]
    )
    for filename, digest in report["related_production_source_sha256"].items():
        lines.append(f"- `{filename}`: `{digest}`")
    if report["comparison_reference_sha256"] is not None:
        lines.extend(
            [
                "",
                "## Comparison-only source references",
                "",
                "These hashes are metadata only. They were not executed by this replay.",
                "",
            ]
        )
        notes = report["comparison_reference_notes"]
        for filename, digest in report["comparison_reference_sha256"].items():
            suffix = f" — {notes[filename]}" if filename in notes else ""
            lines.append(f"- `{filename}`: `{digest}`{suffix}")
    return "\n".join(lines) + "\n"


def _round(value: float, digits: int = 6) -> float:
    return round(float(value), digits)


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Replay deterministic live-dialog scenarios through AudioSegmenter."
    )
    parser.add_argument(
        "--silence-end-ms",
        type=int,
        default=SILENCE_END_MS,
        help="Silence endpoint to evaluate (default: production configuration).",
    )
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument(
        "--stop-behavior",
        choices=(STOP_BEHAVIOR_FORCE_CLEAR, STOP_BEHAVIOR_DRAIN_FLUSH),
        default=STOP_BEHAVIOR_FORCE_CLEAR,
    )
    parser.add_argument(
        "--device-policy",
        choices=(DEVICE_POLICY_ALL, DEVICE_POLICY_PRIMARY_PAIR),
        default=DEVICE_POLICY_ALL,
    )
    parser.add_argument("--echo-deduplication", action="store_true")
    parser.add_argument(
        "--max-pending-batches",
        type=int,
        help="Pending batches per device; each device may also have one active batch.",
    )
    parser.add_argument("--json-output", type=Path)
    parser.add_argument("--compact-json-output", type=Path)
    parser.add_argument("--markdown-output", type=Path)
    parser.add_argument(
        "--generated-at",
        help="Override report timestamp so checked-in baselines are reproducible.",
    )
    parser.add_argument(
        "--frozen-pre-change-hashes",
        action="store_true",
        help=(
            "Attach pre-change hashes as comparison-only metadata. The current "
            "engine is still executed."
        ),
    )
    parser.add_argument("--report-label", default="ad_hoc_policy_replay")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    report = build_report(
        silence_end_ms=args.silence_end_ms,
        workers=args.workers,
        stop_behavior=args.stop_behavior,
        device_policy=args.device_policy,
        echo_deduplication=args.echo_deduplication,
        max_pending_batches=args.max_pending_batches,
        generated_at=args.generated_at,
        report_label=args.report_label,
        comparison_reference_hashes=(
            FROZEN_PRE_CHANGE_SOURCE_HASHES
            if args.frozen_pre_change_hashes
            else None
        ),
        comparison_reference_notes=(
            FROZEN_PRE_CHANGE_SOURCE_NOTES
            if args.frozen_pre_change_hashes
            else None
        ),
    )
    encoded = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.json_output:
        args.json_output.parent.mkdir(parents=True, exist_ok=True)
        args.json_output.write_text(encoded, encoding="utf-8")
    if args.compact_json_output:
        args.compact_json_output.parent.mkdir(parents=True, exist_ok=True)
        args.compact_json_output.write_text(
            json.dumps(
                compact_report(report),
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
    if args.markdown_output:
        args.markdown_output.parent.mkdir(parents=True, exist_ok=True)
        args.markdown_output.write_text(render_markdown(report), encoding="utf-8")
    if not args.json_output and not args.compact_json_output and not args.markdown_output:
        print(encoded, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
