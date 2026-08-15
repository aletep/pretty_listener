from __future__ import annotations

import atexit
from dataclasses import dataclass
import importlib.util
import json
import math
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
from typing import Iterable

from .config import SAMPLE_RATE, SAMPLE_WIDTH_BYTES, data_dir
from .diagnostics import get_logger
from .models import SpeakerActivity, SpeakerTurn
from .neural_voiceprint import extract_neural_voiceprints
from .runtime import resource_path
from .speaker_turns import _normalized_centroid
from .voiceprint import extract_voiceprint

logger = get_logger()

COMMUNITY_BACKEND = "pyannote-community-1"
COMMUNITY_REPO_ID = "pyannote/speaker-diarization-community-1"
COMMUNITY_REVISION = "3533c8cf8e369892e6b79ff1bf80f7b0286a54ee"
COMMUNITY_RUNTIME_VERSION = "1"
COMMUNITY_REQUEST_TIMEOUT_SECONDS = 30.0 * 60.0
COMMUNITY_PROFILE_SECONDS = 20.0
COMMUNITY_PROFILE_WINDOW_SECONDS = 1.5
COMMUNITY_PROFILE_MIN_SECONDS = 0.8


class CommunityDiarizationUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class CommunitySegment:
    started_at: float
    ended_at: float
    speaker: str


@dataclass(frozen=True)
class CommunityDiarizationResult:
    regular: tuple[CommunitySegment, ...]
    exclusive: tuple[CommunitySegment, ...]
    model_revision: str = COMMUNITY_REVISION
    speaker_embeddings: dict[str, tuple[float, ...]] | None = None


@dataclass(frozen=True)
class CommunityRuntime:
    python: Path
    model_path: Path
    worker_script: Path
    revision: str = COMMUNITY_REVISION


def community_install_root() -> Path:
    return (
        data_dir()
        / "models"
        / "diarization"
        / "pyannote-community-1"
        / COMMUNITY_REVISION
    )


def community_worker_script() -> Path:
    """Resolve the sidecar both from source and from a frozen application."""
    source_worker = Path(__file__).with_name("community_worker.py")
    bundled_worker = resource_path("community_worker.py")
    return source_worker if source_worker.is_file() else bundled_worker


def resolve_community_runtime() -> CommunityRuntime:
    configured_python = os.environ.get(
        "PRETTY_LISTENER_COMMUNITY_RUNTIME_PYTHON", ""
    ).strip()
    configured_model = os.environ.get(
        "PRETTY_LISTENER_COMMUNITY_MODEL_PATH", ""
    ).strip()
    install_root = community_install_root()
    managed_install = not configured_python and not configured_model
    model_path = (
        Path(configured_model).expanduser().resolve()
        if configured_model
        else install_root / "model"
    )
    if configured_python:
        runtime_python = Path(configured_python).expanduser().resolve()
    else:
        candidates = (
            install_root / "runtime" / "bin" / "python",
            install_root / "runtime" / "Scripts" / "python.exe",
        )
        runtime_python = next((path for path in candidates if path.is_file()), None)
        try:
            has_local_pyannote = (
                importlib.util.find_spec("pyannote") is not None
                and importlib.util.find_spec("pyannote.audio") is not None
            )
        except (ImportError, ModuleNotFoundError, ValueError):
            has_local_pyannote = False
        if runtime_python is None and has_local_pyannote:
            runtime_python = Path(sys.executable).resolve()
        if runtime_python is None:
            raise CommunityDiarizationUnavailable(
                "Community-1 runtime is not installed. Run "
                "`pretty-listener --install-community-diarization` after accepting "
                "the model conditions on Hugging Face."
            )
    if not runtime_python.is_file():
        raise CommunityDiarizationUnavailable(
            f"Community-1 Python runtime was not found: {runtime_python}"
        )
    if not model_path.is_dir() or not (model_path / "config.yaml").is_file():
        raise CommunityDiarizationUnavailable(
            f"Community-1 model snapshot was not found: {model_path}"
        )
    revision = os.environ.get(
        "PRETTY_LISTENER_COMMUNITY_MODEL_REVISION", ""
    ).strip()
    if managed_install:
        from .community_install import verify_community_install

        verification = verify_community_install(install_root)
        if not verification.get("ready"):
            reasons = verification.get("reasons") or ["integrity verification failed"]
            raise CommunityDiarizationUnavailable(
                "Community-1 managed installation is invalid: "
                + "; ".join(str(reason) for reason in reasons)
            )
        revision = str(
            verification.get("model_revision") or COMMUNITY_REVISION
        )
    elif not revision:
        revision = "external-unverified"
    worker_script = community_worker_script()
    if not worker_script.is_file():
        raise CommunityDiarizationUnavailable(
            f"Community-1 worker script was not found: {worker_script}"
        )
    return CommunityRuntime(
        python=runtime_python,
        model_path=model_path,
        worker_script=worker_script,
        revision=revision,
    )


class _CommunityWorkerClient:
    def __init__(self, runtime: CommunityRuntime) -> None:
        self.runtime = runtime
        self._process: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self._request_id = 0
        self._stdout_queue: queue.Queue[str | None] = queue.Queue()
        self._stdout_thread: threading.Thread | None = None

    def diarize(self, audio_path: Path) -> CommunityDiarizationResult:
        with self._lock:
            self._ensure_started()
            process = self._process
            if process is None or process.stdin is None:
                raise CommunityDiarizationUnavailable(
                    "Community-1 worker did not start."
                )
            self._request_id += 1
            request_id = self._request_id
            request = {
                "request_id": request_id,
                "audio_path": str(audio_path.resolve()),
            }
            try:
                process.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
                process.stdin.flush()
                payload = self._read_payload(COMMUNITY_REQUEST_TIMEOUT_SECONDS)
            except (BrokenPipeError, OSError, TimeoutError) as exc:
                self.close()
                raise CommunityDiarizationUnavailable(
                    f"Community-1 worker failed: {exc}"
                ) from exc
            if payload.get("request_id") != request_id:
                self.close()
                raise CommunityDiarizationUnavailable(
                    "Community-1 worker returned an out-of-order response."
                )
            if not payload.get("ok"):
                message = str(payload.get("error") or "unknown inference error")
                self.close()
                raise RuntimeError(f"Community-1 diarization failed: {message}")
            return _result_from_payload(payload, self.runtime.revision)

    def _ensure_started(self) -> None:
        if self._process is not None and self._process.poll() is None:
            return
        self.close()
        environment = os.environ.copy()
        environment.setdefault("PYANNOTE_METRICS_ENABLED", "0")
        environment.setdefault("HF_HUB_OFFLINE", "1")
        environment.setdefault("TRANSFORMERS_OFFLINE", "1")
        command = [
            str(self.runtime.python),
            str(self.runtime.worker_script),
            "--model",
            str(self.runtime.model_path),
            "--revision",
            self.runtime.revision,
            "--device",
            os.environ.get("PRETTY_LISTENER_COMMUNITY_DEVICE", "cpu"),
            "--parent-pid",
            str(os.getpid()),
        ]
        self._process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env=environment,
        )
        self._stdout_queue = queue.Queue()
        self._stdout_thread = threading.Thread(
            target=self._pump_stdout,
            args=(self._process,),
            name="community-diarization-output",
            daemon=True,
        )
        self._stdout_thread.start()
        payload = self._read_payload(COMMUNITY_REQUEST_TIMEOUT_SECONDS)
        if payload.get("type") != "ready" or not payload.get("ok"):
            message = str(payload.get("error") or "worker initialization failed")
            self.close()
            raise CommunityDiarizationUnavailable(
                f"Community-1 runtime could not be loaded: {message}"
            )

    def _read_payload(self, timeout: float) -> dict[str, object]:
        process = self._process
        if process is None:
            raise CommunityDiarizationUnavailable("Community-1 worker is not running.")
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Community-1 inference timed out")
            try:
                line = self._stdout_queue.get(timeout=remaining)
            except queue.Empty as exc:
                raise TimeoutError("Community-1 inference timed out") from exc
            if line is None:
                return_code = process.poll()
                raise CommunityDiarizationUnavailable(
                    "Community-1 worker exited unexpectedly"
                    + (f" (exit code {return_code})" if return_code is not None else "")
                )
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                logger.warning("ignoring non-JSON Community-1 worker output")
                continue
            if isinstance(payload, dict):
                return payload

    def _pump_stdout(self, process: subprocess.Popen[str]) -> None:
        stream = process.stdout
        if stream is None:
            self._stdout_queue.put(None)
            return
        try:
            for line in stream:
                self._stdout_queue.put(line)
        finally:
            self._stdout_queue.put(None)

    def close(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        if process.poll() is None:
            try:
                if process.stdin is not None:
                    process.stdin.write('{"command":"shutdown"}\n')
                    process.stdin.flush()
                process.wait(timeout=3.0)
            except (BrokenPipeError, OSError, subprocess.TimeoutExpired):
                process.terminate()
                try:
                    process.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3.0)
        for stream in (process.stdin, process.stdout):
            if stream is not None:
                stream.close()
        thread, self._stdout_thread = self._stdout_thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)


_clients_lock = threading.Lock()
_clients: dict[CommunityRuntime, _CommunityWorkerClient] = {}


def _close_clients() -> None:
    with _clients_lock:
        clients = list(_clients.values())
        _clients.clear()
    for client in clients:
        client.close()


atexit.register(_close_clients)


def diarize_with_community(audio_path: Path) -> CommunityDiarizationResult:
    runtime = resolve_community_runtime()
    with _clients_lock:
        client = _clients.get(runtime)
        if client is None:
            client = _CommunityWorkerClient(runtime)
            _clients[runtime] = client
    return client.diarize(audio_path)


def community_result_to_turns(
    result: CommunityDiarizationResult,
    *,
    pcm_bytes: bytes,
    timeline_origin: float,
    device_name: str,
) -> tuple[list[SpeakerTurn], list[SpeakerActivity]]:
    duration_seconds = len(pcm_bytes) / SAMPLE_WIDTH_BYTES / SAMPLE_RATE
    regular_segments = _clamp_segments(result.regular, duration_seconds)
    exclusive_source = _clamp_segments(result.exclusive, duration_seconds)
    ordered_labels = _labels_by_first_activity(exclusive_source, regular_segments)
    label_to_id = {label: index for index, label in enumerate(ordered_labels, start=1)}
    clean_regions = _single_speaker_regions(regular_segments)
    profiles = _speaker_profiles(pcm_bytes, clean_regions, ordered_labels)
    turns: list[SpeakerTurn] = []
    exclusive_segments = _normalized_segments(exclusive_source)
    enrollment_segment = {
        label: max(
            (segment for segment in exclusive_segments if segment.speaker == label),
            key=lambda segment: segment.ended_at - segment.started_at,
            default=None,
        )
        for label in ordered_labels
    }
    for segment in exclusive_segments:
        cluster_id = label_to_id.get(segment.speaker)
        if cluster_id is None:
            continue
        legacy, neural, window_count, profile_seconds = profiles.get(
            segment.speaker,
            (None, None, 0, 0.0),
        )
        duration = max(0.0, segment.ended_at - segment.started_at)
        turns.append(
            SpeakerTurn(
                source="remote",
                started_at=timeline_origin + segment.started_at,
                ended_at=timeline_origin + segment.ended_at,
                sample_rate=SAMPLE_RATE,
                pcm_bytes=b"",
                device_name=device_name,
                speaker_voiceprint=legacy,
                clustering_voiceprint=neural,
                local_cluster_id=cluster_id,
                voiceprint_window_count=window_count,
                speech_duration=duration,
                merge_reason="pyannote_exclusive",
                is_confident_voiceprint=(
                    segment == enrollment_segment.get(segment.speaker)
                    and neural is not None
                    and window_count >= 2
                    and profile_seconds >= 1.5
                ),
                diarization_backend=COMMUNITY_BACKEND,
                diarization_model_revision=result.model_revision,
            )
        )
    activities: list[SpeakerActivity] = []
    for is_exclusive, segments in (
        (False, regular_segments),
        (True, exclusive_source),
    ):
        for segment in _normalized_segments(segments):
            cluster_id = label_to_id.get(segment.speaker)
            if cluster_id is None:
                continue
            activities.append(
                SpeakerActivity(
                    started_at=timeline_origin + segment.started_at,
                    ended_at=timeline_origin + segment.ended_at,
                    local_cluster_id=cluster_id,
                    is_exclusive=is_exclusive,
                    backend=COMMUNITY_BACKEND,
                    model_revision=result.model_revision,
                )
            )
    return turns, activities


def _result_from_payload(
    payload: dict[str, object], revision: str
) -> CommunityDiarizationResult:
    regular = _segments_from_payload(payload.get("regular"))
    exclusive = _segments_from_payload(payload.get("exclusive"))
    raw_embeddings = payload.get("speaker_embeddings")
    embeddings: dict[str, tuple[float, ...]] | None = None
    if isinstance(raw_embeddings, dict):
        parsed: dict[str, tuple[float, ...]] = {}
        for label, raw_vector in raw_embeddings.items():
            if not isinstance(raw_vector, list):
                continue
            vector = tuple(float(value) for value in raw_vector)
            if vector and all(math.isfinite(value) for value in vector):
                parsed[str(label)] = vector
        embeddings = parsed or None
    model_revision = str(payload.get("model_revision") or revision)
    if regular and not exclusive:
        raise RuntimeError("Community-1 returned no exclusive speaker timeline.")
    return CommunityDiarizationResult(
        regular=regular,
        exclusive=exclusive,
        model_revision=model_revision,
        speaker_embeddings=embeddings,
    )


def _segments_from_payload(value: object) -> tuple[CommunitySegment, ...]:
    if not isinstance(value, list):
        return ()
    parsed: list[CommunitySegment] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        try:
            started_at = float(item["start"])
            ended_at = float(item["end"])
            speaker = str(item["speaker"])
        except (KeyError, TypeError, ValueError):
            continue
        if (
            math.isfinite(started_at)
            and math.isfinite(ended_at)
            and ended_at > started_at >= 0.0
            and speaker
        ):
            parsed.append(CommunitySegment(started_at, ended_at, speaker))
    return tuple(_normalized_segments(parsed))


def _normalized_segments(
    segments: Iterable[CommunitySegment],
) -> list[CommunitySegment]:
    return sorted(
        (segment for segment in segments if segment.ended_at > segment.started_at),
        key=lambda segment: (segment.started_at, segment.ended_at, segment.speaker),
    )


def _clamp_segments(
    segments: Iterable[CommunitySegment], duration_seconds: float
) -> tuple[CommunitySegment, ...]:
    clamped: list[CommunitySegment] = []
    for segment in segments:
        started_at = min(duration_seconds, max(0.0, segment.started_at))
        ended_at = min(duration_seconds, max(started_at, segment.ended_at))
        if ended_at - started_at > 1e-6:
            clamped.append(
                CommunitySegment(started_at, ended_at, segment.speaker)
            )
    return tuple(_normalized_segments(clamped))


def _labels_by_first_activity(
    exclusive: Iterable[CommunitySegment], regular: Iterable[CommunitySegment]
) -> list[str]:
    labels: list[str] = []
    for segment in _normalized_segments([*exclusive, *regular]):
        if segment.speaker not in labels:
            labels.append(segment.speaker)
    return labels


def _single_speaker_regions(
    segments: Iterable[CommunitySegment],
) -> dict[str, list[tuple[float, float]]]:
    events: list[tuple[float, int, str]] = []
    for segment in _normalized_segments(segments):
        events.append((segment.started_at, 1, segment.speaker))
        events.append((segment.ended_at, -1, segment.speaker))
    events.sort(key=lambda item: (item[0], item[1]))
    active: dict[str, int] = {}
    regions: dict[str, list[tuple[float, float]]] = {}
    previous: float | None = None
    index = 0
    while index < len(events):
        position = events[index][0]
        active_labels = [label for label, count in active.items() if count > 0]
        if previous is not None and position > previous and len(active_labels) == 1:
            regions.setdefault(active_labels[0], []).append((previous, position))
        while index < len(events) and events[index][0] == position:
            _, delta, label = events[index]
            active[label] = active.get(label, 0) + delta
            if active[label] <= 0:
                active.pop(label, None)
            index += 1
        previous = position
    return regions


def _speaker_profiles(
    pcm_bytes: bytes,
    clean_regions: dict[str, list[tuple[float, float]]],
    labels: list[str],
) -> dict[
    str,
    tuple[list[float] | None, list[float] | None, int, float],
]:
    audio_by_label: dict[str, bytes] = {}
    for label in labels:
        remaining = COMMUNITY_PROFILE_SECONDS
        parts: list[bytes] = []
        for started_at, ended_at in clean_regions.get(label, []):
            if remaining <= 0:
                break
            duration = min(remaining, ended_at - started_at)
            if duration <= 0:
                continue
            byte_start = max(0, round(started_at * SAMPLE_RATE)) * SAMPLE_WIDTH_BYTES
            byte_end = max(byte_start, round((started_at + duration) * SAMPLE_RATE)) * SAMPLE_WIDTH_BYTES
            parts.append(pcm_bytes[byte_start:byte_end])
            remaining -= duration
        audio_by_label[label] = b"".join(parts)

    window_owner: list[str] = []
    windows: list[bytes] = []
    for label, audio in audio_by_label.items():
        sample_count = len(audio) // SAMPLE_WIDTH_BYTES
        window_samples = round(COMMUNITY_PROFILE_WINDOW_SECONDS * SAMPLE_RATE)
        min_samples = round(COMMUNITY_PROFILE_MIN_SECONDS * SAMPLE_RATE)
        cursor = 0
        while cursor < sample_count:
            end = min(sample_count, cursor + window_samples)
            if end - cursor < min_samples:
                break
            windows.append(
                audio[
                    cursor * SAMPLE_WIDTH_BYTES : end * SAMPLE_WIDTH_BYTES
                ]
            )
            window_owner.append(label)
            cursor = end
    neural_windows = extract_neural_voiceprints(
        windows,
        SAMPLE_RATE,
        SAMPLE_WIDTH_BYTES,
    )
    vectors_by_label: dict[str, list[list[float]]] = {}
    for label, vector in zip(window_owner, neural_windows):
        if vector is not None:
            vectors_by_label.setdefault(label, []).append(vector)

    profiles: dict[
        str,
        tuple[list[float] | None, list[float] | None, int, float],
    ] = {}
    for label in labels:
        audio = audio_by_label.get(label, b"")
        vectors = vectors_by_label.get(label, [])
        seconds = len(audio) / SAMPLE_WIDTH_BYTES / SAMPLE_RATE
        profiles[label] = (
            extract_voiceprint(audio, SAMPLE_RATE, SAMPLE_WIDTH_BYTES),
            _normalized_centroid(vectors) if vectors else None,
            len(vectors),
            seconds,
        )
    return profiles
