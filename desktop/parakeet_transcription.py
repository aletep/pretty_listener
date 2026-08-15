from __future__ import annotations

"""Offline Parakeet transcription for imported media.

This module deliberately does not participate in live transcription.  Parakeet
TDT v3 is an offline, full-utterance model, so the production contract is a
single atomic media decode that returns the same speaker-neutral
``TimedWordTranscript`` used by the Whisper import path.  Speaker attribution
continues to happen in :func:`pretty_listener.transcription.attribute_timed_media`.
"""

import concurrent.futures
import ctypes
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
import time
from typing import Callable, Literal, Mapping, Sequence

from .config import SAMPLE_RATE, SAMPLE_WIDTH_BYTES
from .parakeet_install import ParakeetRuntime, resolve_parakeet_runtime
from .transcription import (
    TimedMediaDecodeWindow,
    TimedWordToken,
    TimedWordTranscript,
    _OwnedWindowWord,
    _deduplicate_owned_window_words,
    _write_timed_media_decode_window,
)


PARAKEET_MODEL_ID = "parakeet"
PARAKEET_BACKEND_ID = "nemo-speech"
PARAKEET_SHORT_MEDIA_SECONDS = 300.0
PARAKEET_SHORT_CORE_SECONDS = 29.0
PARAKEET_LONG_CORE_SECONDS = 59.0
PARAKEET_CONTEXT_SECONDS = 0.5
PARAKEET_DEFAULT_TIMEOUT_SECONDS = 60.0 * 60.0
PARAKEET_TIMESTAMP_TOLERANCE_SECONDS = 0.05
# TDT predicts token duration in encoder frames.  The final token can end a few
# frames after the PCM boundary; the benchmark established 0.5 s as a safe
# upper bound before clamping to the actual input duration.
PARAKEET_TERMINAL_OVERRUN_SECONDS = 0.5

ParakeetDecodeProfile = Literal[
    "auto",
    "short_single",
    "short_dual",
    "whole_file",
    "chunks_29_0_5",
    "chunks_59_0_5",
]
ProgressCallback = Callable[[int, int], None]
CancellationCheck = Callable[[], bool]


class ParakeetTranscriptionError(RuntimeError):
    """Base class for a failed atomic Parakeet media decode."""

    partial_transcript_discarded = True


class ParakeetInputError(ParakeetTranscriptionError):
    """The source audio or requested decode profile is invalid."""


class ParakeetProcessError(ParakeetTranscriptionError):
    """NeMo-Speech could not complete the decode process."""

    def __init__(
        self,
        message: str,
        *,
        return_code: int | None = None,
        stderr: str = "",
    ) -> None:
        super().__init__(message)
        self.return_code = return_code
        self.stderr = stderr


class ParakeetTimeoutError(ParakeetProcessError):
    """NeMo-Speech exceeded the per-file timeout."""


class ParakeetOutputError(ParakeetTranscriptionError):
    """NeMo-Speech returned incomplete or unsafe word timestamps."""


class ParakeetCancelledError(
    concurrent.futures.CancelledError,
    ParakeetTranscriptionError,
):
    """The caller cancelled the decode and its complete result was discarded."""


@dataclass(frozen=True)
class ParakeetDecodeOutcome:
    """A transcript plus enough detail for import diagnostics."""

    transcript: TimedWordTranscript
    profile: str
    selected_candidate: str
    candidate_word_counts: Mapping[str, int]
    elapsed_seconds: float
    runtime_backend: str
    runtime_version: str
    model_revision: str


@dataclass(frozen=True)
class ParakeetBatchInput:
    """One whole-WAV item in a shared offline NeMo-Speech invocation."""

    key: str
    audio_path: str
    duration_seconds: float | None = None


@dataclass(frozen=True)
class _Candidate:
    candidate_id: str
    windows: tuple[TimedMediaDecodeWindow, ...]


@dataclass(frozen=True)
class _WindowArtifact:
    candidate_id: str
    window_index: int
    window_count: int
    input_path: Path
    output_path: Path
    core_start: float
    core_end: float
    actual_decode_start: float
    actual_decode_duration: float

    @property
    def is_last(self) -> bool:
        return self.window_index == self.window_count - 1


def decode_parakeet_timed_media(
    audio_path: str | os.PathLike[str],
    *,
    duration_seconds: float | None = None,
    runtime: ParakeetRuntime | None = None,
    profile: ParakeetDecodeProfile = "auto",
    language: str | None = None,
    timeout_seconds: float = PARAKEET_DEFAULT_TIMEOUT_SECONDS,
    cancellation_check: CancellationCheck | None = None,
    progress_callback: ProgressCallback | None = None,
) -> TimedWordTranscript:
    """Atomically decode imported media and return word timestamps.

    ``auto`` uses the benchmark winner: one shared NeMo-Speech process runs
    whole-file plus 29+0.5 windows for media up to five minutes, and 59+0.5
    windows for longer media.  The short-file candidate with more normalized
    words wins; ties prefer the whole-file candidate.  Any process/output error
    discards every candidate so the caller can fall back for the whole file.
    """

    return decode_parakeet_timed_media_with_details(
        audio_path,
        duration_seconds=duration_seconds,
        runtime=runtime,
        profile=profile,
        language=language,
        timeout_seconds=timeout_seconds,
        cancellation_check=cancellation_check,
        progress_callback=progress_callback,
    ).transcript


def decode_parakeet_timed_media_with_details(
    audio_path: str | os.PathLike[str],
    *,
    duration_seconds: float | None = None,
    runtime: ParakeetRuntime | None = None,
    profile: ParakeetDecodeProfile = "auto",
    language: str | None = None,
    timeout_seconds: float = PARAKEET_DEFAULT_TIMEOUT_SECONDS,
    cancellation_check: CancellationCheck | None = None,
    progress_callback: ProgressCallback | None = None,
) -> ParakeetDecodeOutcome:
    """Detailed variant of :func:`decode_parakeet_timed_media`."""

    if _cancelled(cancellation_check):
        raise ParakeetCancelledError("Parakeet media decode was cancelled.")
    source_path, source_duration = _inspect_source_wav(audio_path)
    duration = _resolve_duration(duration_seconds, source_duration)
    timeout = _finite_number(timeout_seconds, "timeout_seconds")
    if timeout <= 0.0:
        raise ParakeetInputError("Parakeet timeout_seconds must be positive.")
    requested_language = _normalize_language(language)
    selected_profile, candidates = _decode_candidates(profile, duration)
    resolved_runtime = runtime or resolve_parakeet_runtime()
    _validate_runtime(resolved_runtime)

    total_windows = sum(len(candidate.windows) for candidate in candidates)
    if progress_callback is not None:
        progress_callback(0, total_windows)
    started_at = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="pretty-listener-parakeet-") as value:
        work_dir = Path(value)
        input_dir = work_dir / "inputs"
        output_dir = work_dir / "outputs"
        input_dir.mkdir()
        output_dir.mkdir()
        artifacts = _prepare_inputs(
            source_path,
            candidates,
            input_dir=input_dir,
            output_dir=output_dir,
        )
        command = _command(
            resolved_runtime,
            input_dir=input_dir,
            output_dir=output_dir,
            language=requested_language,
        )
        _run_process_atomic(
            command,
            work_dir=work_dir,
            timeout_seconds=timeout,
            cancellation_check=cancellation_check,
            environment=_runtime_environment(resolved_runtime),
        )
        _validate_output_set(artifacts, output_dir)
        transcripts = _parse_candidates(
            source_path,
            duration,
            candidates,
            artifacts,
            requested_language=requested_language,
        )

    selected_candidate = _select_candidate(candidates, transcripts)
    transcript = transcripts[selected_candidate]
    counts = {
        candidate.candidate_id: _normalized_word_count(
            transcripts[candidate.candidate_id]
        )
        for candidate in candidates
    }
    if progress_callback is not None:
        progress_callback(total_windows, total_windows)
    return ParakeetDecodeOutcome(
        transcript=transcript,
        profile=selected_profile,
        selected_candidate=selected_candidate,
        candidate_word_counts=counts,
        elapsed_seconds=time.monotonic() - started_at,
        runtime_backend=resolved_runtime.runtime_backend,
        runtime_version=resolved_runtime.runtime_version,
        model_revision=resolved_runtime.model_revision,
    )


def decode_parakeet_timed_media_batch(
    inputs: Sequence[ParakeetBatchInput],
    *,
    runtime: ParakeetRuntime | None = None,
    language: str | None = None,
    timeout_seconds: float = PARAKEET_DEFAULT_TIMEOUT_SECONDS,
    cancellation_check: CancellationCheck | None = None,
    progress_callback: ProgressCallback | None = None,
) -> dict[str, TimedWordTranscript]:
    """Decode multiple complete WAVs with one CLI process/model load.

    This is the production primitive for already-cut speaker turns.  It avoids
    loading the 0.6B model once per turn while preserving atomic semantics: if
    any output is missing or corrupt, no result mapping is returned.
    """

    items = tuple(inputs)
    if not items:
        return {}
    if _cancelled(cancellation_check):
        raise ParakeetCancelledError("Parakeet batch decode was cancelled.")
    seen_keys: set[str] = set()
    inspected: list[tuple[ParakeetBatchInput, Path, float]] = []
    for index, item in enumerate(items):
        if not isinstance(item, ParakeetBatchInput):
            raise ParakeetInputError(
                f"Parakeet batch item {index} has an invalid type."
            )
        if not item.key or item.key in seen_keys:
            raise ParakeetInputError(
                "Parakeet batch input keys must be non-empty and unique."
            )
        seen_keys.add(item.key)
        source_path, observed_duration = _inspect_source_wav(item.audio_path)
        duration = _resolve_duration(item.duration_seconds, observed_duration)
        inspected.append((item, source_path, duration))
    timeout = _finite_number(timeout_seconds, "timeout_seconds")
    if timeout <= 0.0:
        raise ParakeetInputError("Parakeet timeout_seconds must be positive.")
    requested_language = _normalize_language(language)
    resolved_runtime = runtime or resolve_parakeet_runtime()
    _validate_runtime(resolved_runtime)
    if progress_callback is not None:
        progress_callback(0, len(inspected))

    with tempfile.TemporaryDirectory(
        prefix="pretty-listener-parakeet-batch-"
    ) as value:
        work_dir = Path(value)
        input_dir = work_dir / "inputs"
        output_dir = work_dir / "outputs"
        input_dir.mkdir()
        output_dir.mkdir()
        candidates: list[_Candidate] = []
        source_by_candidate: dict[str, tuple[str, float]] = {}
        key_by_candidate: dict[str, str] = {}
        for index, (item, source_path, duration) in enumerate(inspected):
            candidate_id = f"item_{index:04d}"
            candidates.append(
                _Candidate(
                    candidate_id,
                    (
                        TimedMediaDecodeWindow(
                            core_start=0.0,
                            core_end=duration,
                            decode_start=0.0,
                            decode_end=duration,
                        ),
                    ),
                )
            )
            source_by_candidate[candidate_id] = (str(source_path), duration)
            key_by_candidate[candidate_id] = item.key

        # _prepare_inputs consumes one source path.  Batch items reference
        # different WAVs, so prepare their one-window candidates separately in
        # the same directories while retaining globally unique candidate ids.
        artifacts: list[_WindowArtifact] = []
        for candidate, (_item, source_path, _duration) in zip(
            candidates, inspected, strict=True
        ):
            artifacts.extend(
                _prepare_inputs(
                    source_path,
                    (candidate,),
                    input_dir=input_dir,
                    output_dir=output_dir,
                )
            )
        command = _command(
            resolved_runtime,
            input_dir=input_dir,
            output_dir=output_dir,
            language=requested_language,
        )
        _run_process_atomic(
            command,
            work_dir=work_dir,
            timeout_seconds=timeout,
            cancellation_check=cancellation_check,
            environment=_runtime_environment(resolved_runtime),
        )
        _validate_output_set(artifacts, output_dir)

        recognized_at = time.time()
        decoded: dict[str, TimedWordTranscript] = {}
        for artifact in artifacts:
            source_audio_path, duration = source_by_candidate[
                artifact.candidate_id
            ]
            owned, languages = _parse_window_output(artifact, duration)
            language_weights = {
                candidate: len(owned) for candidate in languages
            }
            transcript = TimedWordTranscript(
                audio_path=source_audio_path,
                duration_seconds=duration,
                words=tuple(item.token for item in owned),
                recognized_at=recognized_at,
                language=_result_language(
                    requested_language,
                    language_weights,
                ),
                language_probability=None,
            )
            try:
                transcript.to_dict()
            except (TypeError, ValueError) as exc:
                raise ParakeetOutputError(
                    f"Unsafe Parakeet batch transcript for "
                    f"{artifact.candidate_id}: {exc}"
                ) from exc
            decoded[key_by_candidate[artifact.candidate_id]] = transcript

    if progress_callback is not None:
        progress_callback(len(inspected), len(inspected))
    return decoded


def _inspect_source_wav(
    audio_path: str | os.PathLike[str],
) -> tuple[Path, float]:
    import wave

    raw_path = Path(audio_path).expanduser()
    if not raw_path.is_file():
        raise ParakeetInputError(f"Parakeet source WAV was not found: {raw_path}")
    try:
        with wave.open(str(raw_path), "rb") as source:
            channels = source.getnchannels()
            sample_width = source.getsampwidth()
            sample_rate = source.getframerate()
            frame_count = source.getnframes()
            compression = source.getcomptype()
    except (OSError, EOFError, wave.Error) as exc:
        raise ParakeetInputError(f"Parakeet source is not a valid WAV: {exc}") from exc
    if (
        channels != 1
        or sample_width != SAMPLE_WIDTH_BYTES
        or sample_rate != SAMPLE_RATE
        or compression != "NONE"
    ):
        raise ParakeetInputError(
            "Parakeet import requires mono 16 kHz 16-bit PCM WAV audio."
        )
    if frame_count <= 0:
        raise ParakeetInputError("Parakeet source WAV contains no audio frames.")
    return raw_path.resolve(), frame_count / sample_rate


def _resolve_duration(requested: float | None, observed: float) -> float:
    if requested is None:
        return observed
    duration = _finite_number(requested, "duration_seconds")
    if duration <= 0.0:
        raise ParakeetInputError("Parakeet duration_seconds must be positive.")
    tolerance = max(0.05, 1.0 / SAMPLE_RATE)
    if abs(duration - observed) > tolerance:
        raise ParakeetInputError(
            "Parakeet duration_seconds does not match the source WAV "
            f"({duration:.3f}s requested, {observed:.3f}s observed)."
        )
    return observed


def _finite_number(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ParakeetInputError(f"Parakeet {field} must be numeric.")
    result = float(value)
    if not math.isfinite(result):
        raise ParakeetInputError(f"Parakeet {field} must be finite.")
    return result


def _normalize_language(language: str | None) -> str | None:
    if language is None:
        return None
    if not isinstance(language, str):
        raise ParakeetInputError("Parakeet language must be a string or null.")
    normalized = language.strip()
    return normalized or None


def _validate_runtime(runtime: ParakeetRuntime) -> None:
    if runtime.runtime_backend != PARAKEET_BACKEND_ID:
        raise ParakeetInputError(
            "Parakeet runtime backend must be " + PARAKEET_BACKEND_ID + "."
        )
    if runtime.runtime_device != "cpu":
        raise ParakeetInputError(
            "The production Parakeet profile currently requires the pinned "
            "CPU runtime."
        )
    if not runtime.executable.is_file():
        raise ParakeetProcessError(
            f"NeMo-Speech executable is unavailable: {runtime.executable}"
        )
    if os.name != "nt" and not os.access(runtime.executable, os.X_OK):
        raise ParakeetProcessError(
            f"NeMo-Speech executable is not executable: {runtime.executable}"
        )
    if not runtime.model_path.is_file():
        raise ParakeetProcessError(
            f"Parakeet model is unavailable: {runtime.model_path}"
        )
    if runtime.model_path.suffix.casefold() != ".gguf":
        raise ParakeetProcessError("Parakeet runtime model must be a GGUF file.")


def _decode_candidates(
    profile: str,
    duration: float,
) -> tuple[str, tuple[_Candidate, ...]]:
    normalized = str(profile or "auto").strip().casefold()
    if normalized == "auto":
        if duration <= PARAKEET_SHORT_CORE_SECONDS:
            normalized = "short_single"
        elif duration <= PARAKEET_SHORT_MEDIA_SECONDS:
            normalized = "short_dual"
        else:
            normalized = "chunks_59_0_5"
    elif normalized == "short_dual" and duration <= PARAKEET_SHORT_CORE_SECONDS:
        # The 29-second chunk is byte-identical to whole-file here.  Running it
        # twice only doubles inference latency and cannot change the candidate.
        normalized = "short_single"
    whole = _Candidate(
        "whole_file",
        (
            TimedMediaDecodeWindow(
                core_start=0.0,
                core_end=duration,
                decode_start=0.0,
                decode_end=duration,
            ),
        ),
    )
    chunks_29 = _Candidate(
        "chunks_29_0_5",
        _build_windows(
            duration,
            core_seconds=PARAKEET_SHORT_CORE_SECONDS,
            context_seconds=PARAKEET_CONTEXT_SECONDS,
        ),
    )
    chunks_59 = _Candidate(
        "chunks_59_0_5",
        _build_windows(
            duration,
            core_seconds=PARAKEET_LONG_CORE_SECONDS,
            context_seconds=PARAKEET_CONTEXT_SECONDS,
        ),
    )
    by_profile: dict[str, tuple[_Candidate, ...]] = {
        "short_single": (whole,),
        "short_dual": (whole, chunks_29),
        "whole_file": (whole,),
        "chunks_29_0_5": (chunks_29,),
        "chunks_59_0_5": (chunks_59,),
    }
    candidates = by_profile.get(normalized)
    if candidates is None:
        raise ParakeetInputError(f"Unknown Parakeet decode profile: {profile!r}")
    return normalized, candidates


def _build_windows(
    duration: float,
    *,
    core_seconds: float,
    context_seconds: float,
) -> tuple[TimedMediaDecodeWindow, ...]:
    windows: list[TimedMediaDecodeWindow] = []
    core_start = 0.0
    while core_start < duration:
        core_end = min(duration, core_start + core_seconds)
        windows.append(
            TimedMediaDecodeWindow(
                core_start=core_start,
                core_end=core_end,
                decode_start=max(0.0, core_start - context_seconds),
                decode_end=min(duration, core_end + context_seconds),
            )
        )
        core_start = core_end
    return tuple(windows)


def _prepare_inputs(
    source_path: Path,
    candidates: Sequence[_Candidate],
    *,
    input_dir: Path,
    output_dir: Path,
) -> tuple[_WindowArtifact, ...]:
    artifacts: list[_WindowArtifact] = []
    for candidate in candidates:
        for index, window in enumerate(candidate.windows):
            name = f"{candidate.candidate_id}__w{index:04d}.wav"
            temporary_path, actual_start, actual_duration = (
                _write_timed_media_decode_window(str(source_path), window)
            )
            input_path = input_dir / name
            try:
                os.replace(temporary_path, input_path)
            except Exception:
                temporary_path.unlink(missing_ok=True)
                raise
            artifacts.append(
                _WindowArtifact(
                    candidate_id=candidate.candidate_id,
                    window_index=index,
                    window_count=len(candidate.windows),
                    input_path=input_path,
                    output_path=output_dir / Path(name).with_suffix(".json"),
                    core_start=window.core_start,
                    core_end=window.core_end,
                    actual_decode_start=actual_start,
                    actual_decode_duration=actual_duration,
                )
            )
    return tuple(artifacts)


def _command(
    runtime: ParakeetRuntime,
    *,
    input_dir: Path,
    output_dir: Path,
    language: str | None,
) -> list[str]:
    command = [
        str(runtime.executable),
        "transcribe",
        str(input_dir),
        "--model",
        str(runtime.model_path),
        "--output-dir",
        str(output_dir),
        "--concurrency",
        "1",
        "--format",
        "json",
        "--word-times",
        "--device",
        "cpu",
    ]
    if language is not None:
        command.extend(("--language", language))
    return command


def _runtime_environment(runtime: ParakeetRuntime) -> dict[str, str]:
    environment = os.environ.copy()
    runtime_root = runtime.executable.parent.parent
    runtime_bin = runtime.executable.parent
    runtime_lib = runtime_root / "lib"
    for injected_name in (
        "LD_PRELOAD",
        "LD_AUDIT",
        "DYLD_INSERT_LIBRARIES",
        "DYLD_FORCE_FLAT_NAMESPACE",
    ):
        environment.pop(injected_name, None)
    if os.name == "nt":  # pragma: no cover - Windows release smoke coverage
        system_root = Path(environment.get("SystemRoot", r"C:\Windows"))
        entries = (
            runtime_bin,
            runtime_lib,
            system_root / "System32",
            system_root,
        )
        environment["PATH"] = os.pathsep.join(
            str(path) for path in entries if path.is_dir()
        )
    elif _is_linux():
        environment.pop("DYLD_LIBRARY_PATH", None)
        environment["LD_LIBRARY_PATH"] = (
            str(runtime_lib) if runtime_lib.is_dir() else ""
        )
    else:
        environment.pop("LD_LIBRARY_PATH", None)
        environment["DYLD_LIBRARY_PATH"] = (
            str(runtime_lib) if runtime_lib.is_dir() else ""
        )
    return environment


def _run_process_atomic(
    command: Sequence[str],
    *,
    work_dir: Path,
    timeout_seconds: float,
    cancellation_check: CancellationCheck | None,
    environment: Mapping[str, str] | None = None,
) -> None:
    stdout_path = work_dir / "nemo-speech.stdout"
    stderr_path = work_dir / "nemo-speech.stderr"
    started_at = time.monotonic()
    with stdout_path.open("wb") as stdout, stderr_path.open("wb") as stderr:
        try:
            process = subprocess.Popen(
                list(command),
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=stderr,
                env=None if environment is None else dict(environment),
                start_new_session=os.name == "posix",
                creationflags=(
                    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                    if os.name == "nt"
                    else 0
                ),
                preexec_fn=(
                    _set_linux_parent_death_signal
                    if os.name == "posix" and _is_linux()
                    else None
                ),
            )
        except OSError as exc:
            raise ParakeetProcessError(
                f"Could not start NeMo-Speech: {exc}"
            ) from exc
        try:
            while process.poll() is None:
                if _cancelled(cancellation_check):
                    _terminate_process(process)
                    raise ParakeetCancelledError(
                        "Parakeet media decode was cancelled; no partial "
                        "result was kept."
                    )
                if time.monotonic() - started_at > timeout_seconds:
                    _terminate_process(process)
                    raise ParakeetTimeoutError(
                        "NeMo-Speech timed out; no partial result was kept."
                    )
                time.sleep(0.02)
            return_code = process.wait()
        except BaseException:
            _terminate_process(process)
            raise
    stderr_text = _bounded_text(stderr_path)
    if _cancelled(cancellation_check):
        raise ParakeetCancelledError(
            "Parakeet media decode was cancelled; no partial result was kept."
        )
    if return_code != 0:
        detail = stderr_text.strip()
        message = f"NeMo-Speech exited with status {return_code}."
        if detail:
            message += " " + detail
        raise ParakeetProcessError(
            message,
            return_code=return_code,
            stderr=stderr_text,
        )


def _is_linux() -> bool:
    import sys

    return sys.platform.startswith("linux")


def _set_linux_parent_death_signal() -> None:
    """Ensure a force-killed ProcessPool worker cannot orphan NeMo-Speech."""

    # Linux PR_SET_PDEATHSIG.  Recheck PPID after prctl to close the race where
    # the worker dies between fork and the prctl call.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0:
        error_number = ctypes.get_errno()
        raise OSError(error_number, os.strerror(error_number))
    if os.getppid() == 1:
        os.kill(os.getpid(), signal.SIGKILL)


def _terminate_process(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGTERM)
        else:  # pragma: no cover - exercised by Windows packaging smoke tests
            process.terminate()
        process.wait(timeout=2.0)
    except (OSError, subprocess.TimeoutExpired):
        try:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:  # pragma: no cover
                process.kill()
        except OSError:
            pass
        try:
            process.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            pass


def _bounded_text(path: Path, maximum_bytes: int = 32 * 1024) -> str:
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - maximum_bytes))
            return handle.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def _cancelled(check: CancellationCheck | None) -> bool:
    return bool(check is not None and check())


def _validate_output_set(
    artifacts: Sequence[_WindowArtifact],
    output_dir: Path,
) -> None:
    expected = {artifact.output_path.resolve() for artifact in artifacts}
    observed = {path.resolve() for path in output_dir.rglob("*.json")}
    if expected == observed:
        return
    missing = sorted(path.name for path in expected - observed)
    extra = sorted(path.name for path in observed - expected)
    raise ParakeetOutputError(
        "NeMo-Speech output set is incomplete or ambiguous; "
        f"missing={missing}, extra={extra}. No partial result was kept."
    )


def _parse_candidates(
    source_path: Path,
    duration: float,
    candidates: Sequence[_Candidate],
    artifacts: Sequence[_WindowArtifact],
    *,
    requested_language: str | None,
) -> dict[str, TimedWordTranscript]:
    by_candidate: dict[str, list[_WindowArtifact]] = {
        candidate.candidate_id: [] for candidate in candidates
    }
    for artifact in artifacts:
        by_candidate[artifact.candidate_id].append(artifact)
    recognized_at = time.time()
    transcripts: dict[str, TimedWordTranscript] = {}
    for candidate in candidates:
        owned: list[_OwnedWindowWord] = []
        language_weights: dict[str, int] = {}
        for artifact in by_candidate[candidate.candidate_id]:
            window_words, languages = _parse_window_output(artifact, duration)
            owned.extend(window_words)
            for language in languages:
                language_weights[language] = (
                    language_weights.get(language, 0) + len(window_words)
                )
        deduplicated = _deduplicate_owned_window_words(owned)
        language = _result_language(requested_language, language_weights)
        transcript = TimedWordTranscript(
            audio_path=str(source_path),
            duration_seconds=duration,
            words=tuple(item.token for item in deduplicated),
            recognized_at=recognized_at,
            language=language,
            language_probability=None,
        )
        try:
            transcript.to_dict()
        except (TypeError, ValueError) as exc:
            raise ParakeetOutputError(
                f"Unsafe Parakeet transcript for {candidate.candidate_id}: {exc}"
            ) from exc
        transcripts[candidate.candidate_id] = transcript
    return transcripts


def _parse_window_output(
    artifact: _WindowArtifact,
    media_duration: float,
) -> tuple[list[_OwnedWindowWord], tuple[str, ...]]:
    try:
        raw_value = json.loads(artifact.output_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ParakeetOutputError(
            f"Invalid NeMo-Speech JSON output {artifact.output_path.name}: {exc}"
        ) from exc
    if not isinstance(raw_value, Mapping):
        raise ParakeetOutputError(
            f"NeMo-Speech output {artifact.output_path.name} must be an object."
        )
    source_value = raw_value.get("file")
    if source_value is not None and (
        not isinstance(source_value, str)
        or Path(source_value).expanduser().resolve() != artifact.input_path.resolve()
    ):
        raise ParakeetOutputError(
            f"NeMo-Speech output {artifact.output_path.name} belongs to another input."
        )
    raw_words = raw_value.get("words")
    if not isinstance(raw_words, list):
        raise ParakeetOutputError(
            f"NeMo-Speech output {artifact.output_path.name} has no words array."
        )
    text = raw_value.get("text", "")
    if not isinstance(text, str):
        raise ParakeetOutputError(
            f"NeMo-Speech output {artifact.output_path.name} has invalid text."
        )
    if text.strip() and not raw_words:
        raise ParakeetOutputError(
            f"NeMo-Speech returned text without word timestamps for "
            f"{artifact.input_path.name}."
        )
    if raw_words:
        word_values = [
            raw_word.get("word")
            for raw_word in raw_words
            if isinstance(raw_word, Mapping)
        ]
        if len(word_values) == len(raw_words) and _normalized_text_tokens(text) != [
            token
            for value in word_values
            if isinstance(value, str)
            for token in _normalized_text_tokens(value)
        ]:
            raise ParakeetOutputError(
                f"NeMo-Speech text and timed words disagree for "
                f"{artifact.input_path.name}."
            )
    raw_languages = raw_value.get("languages", [])
    if not isinstance(raw_languages, list) or any(
        not isinstance(language, str) for language in raw_languages
    ):
        raise ParakeetOutputError(
            f"NeMo-Speech output {artifact.output_path.name} has invalid languages."
        )

    owned: list[_OwnedWindowWord] = []
    for word_index, raw_word in enumerate(raw_words):
        if not isinstance(raw_word, Mapping):
            raise ParakeetOutputError(
                f"{artifact.output_path.name}.words[{word_index}] must be an object."
            )
        word_text = _word_text(
            raw_word.get("word"),
            f"{artifact.output_path.name}.words[{word_index}].word",
        )
        started_at = _output_number(
            raw_word.get("start"),
            f"{artifact.output_path.name}.words[{word_index}].start",
        )
        ended_at = _output_number(
            raw_word.get("end"),
            f"{artifact.output_path.name}.words[{word_index}].end",
        )
        if (
            started_at < -PARAKEET_TIMESTAMP_TOLERANCE_SECONDS
            or ended_at < started_at
            or ended_at
            > artifact.actual_decode_duration + PARAKEET_TERMINAL_OVERRUN_SECONDS
        ):
            raise ParakeetOutputError(
                f"NeMo-Speech returned an out-of-window timestamp for "
                f"{artifact.input_path.name} word {word_index}."
            )
        local_start = min(artifact.actual_decode_duration, max(0.0, started_at))
        local_end = min(
            artifact.actual_decode_duration,
            max(local_start, ended_at),
        )
        absolute_start = min(
            media_duration,
            max(0.0, artifact.actual_decode_start + local_start),
        )
        absolute_end = min(
            media_duration,
            max(absolute_start, artifact.actual_decode_start + local_end),
        )
        midpoint = absolute_start + ((absolute_end - absolute_start) / 2.0)
        if midpoint < artifact.core_start:
            continue
        if midpoint > artifact.core_end or (
            math.isclose(midpoint, artifact.core_end, abs_tol=1e-9)
            and not artifact.is_last
        ):
            continue
        owned.append(
            _OwnedWindowWord(
                token=TimedWordToken(
                    started_at=absolute_start,
                    ended_at=absolute_end,
                    text=word_text,
                ),
                window_index=artifact.window_index,
                word_index=word_index,
                core_start=artifact.core_start,
                core_end=artifact.core_end,
            )
        )
    return owned, tuple(raw_languages)


def _output_number(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ParakeetOutputError(f"{field} must be numeric.")
    result = float(value)
    if not math.isfinite(result):
        raise ParakeetOutputError(f"{field} must be finite.")
    return result


_ATTACHING_PUNCTUATION = frozenset(".,!?;:%)]}\u201d\u2019")


def _word_text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ParakeetOutputError(f"{field} must be non-empty text.")
    if value[0].isspace() or value.lstrip()[0] in _ATTACHING_PUNCTUATION:
        return value
    # attribute_timed_media concatenates Whisper pieces.  NeMo words do not
    # include Whisper's leading space, so add it except for attached punctuation.
    return " " + value


def _normalized_text_tokens(value: str) -> list[str]:
    return re.findall(r"[^\W_]+", value.casefold(), flags=re.UNICODE)


def _result_language(
    requested: str | None,
    weights: Mapping[str, int],
) -> str | None:
    if requested is not None and requested.casefold() != "auto":
        return requested
    if not weights:
        return None if requested == "auto" else requested
    return min(weights, key=lambda language: (-weights[language], language))


def _normalized_word_count(transcript: TimedWordTranscript) -> int:
    return sum(
        1
        for word in transcript.words
        if any(character.isalnum() for character in word.text.casefold())
    )


def _select_candidate(
    candidates: Sequence[_Candidate],
    transcripts: Mapping[str, TimedWordTranscript],
) -> str:
    # Candidate order is a deliberate tie breaker: short_dual puts whole-file
    # first because it has no seam risk.
    return max(
        candidates,
        key=lambda candidate: _normalized_word_count(
            transcripts[candidate.candidate_id]
        ),
    ).candidate_id
