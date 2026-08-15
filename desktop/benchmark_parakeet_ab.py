from __future__ import annotations

"""Reproducible Parakeet A/B benchmark on frozen Community-1 timelines.

The harness drives the official ``nemo-speech transcribe DIRECTORY`` command.
All windows for one mode/repeat share one CLI process and therefore one loaded
GGUF model.  A batch receipt is written atomically only after every clip has
valid word timestamps and has been scored.
"""

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import time
from typing import Any, Mapping, Sequence
import wave

try:
    from .benchmark_context_ab import (
        DEFAULT_COMMUNITY_REVISION,
        ContextBenchmarkError,
        _ClipContext,
        _ensure_separate_roots,
        _json_sha256,
        _load_clip_context,
        _load_json,
        _mapping,
        _result_speaker,
        _sha256,
        _window_unit_texts,
        aggregate_context_runs,
        score_hypothesis,
    )
except ImportError:  # pragma: no cover - direct source-checkout execution
    from pretty_listener.benchmark_context_ab import (
        DEFAULT_COMMUNITY_REVISION,
        ContextBenchmarkError,
        _ClipContext,
        _ensure_separate_roots,
        _json_sha256,
        _load_clip_context,
        _load_json,
        _mapping,
        _result_speaker,
        _sha256,
        _window_unit_texts,
        aggregate_context_runs,
        score_hypothesis,
    )


SCHEMA_VERSION = 1
PLAN_FILENAME = "PARAKEET_AB_PLAN.json"
SUMMARY_FILENAME = "parakeet_ab_summary.json"
REPORT_FILENAME = "PARAKEET_AB_REPORT.md"
DEFAULT_REPEATS = 3
DEFAULT_TIMEOUT_SECONDS = 4 * 60 * 60
TIMESTAMP_TOLERANCE_SECONDS = 0.05
# TDT timestamps encode the predicted token duration rather than clipping the
# final span to the input.  With Parakeet TDT v3 that span can legitimately end
# a few encoder frames after the last PCM sample.  Keep accepting that bounded
# terminal geometry, then clamp below; larger excursions still fail the batch.
TDT_TERMINAL_OVERRUN_TOLERANCE_SECONDS = 0.5


class ParakeetBenchmarkError(ContextBenchmarkError):
    """Raised when an input, CLI result, or resumable receipt is unsafe."""


@dataclass(frozen=True)
class ParakeetMode:
    id: str
    label: str
    strategy: str
    core_seconds: float | None = None
    context_seconds: float = 0.0

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


PARAKEET_MODES: tuple[ParakeetMode, ...] = (
    ParakeetMode("whole_file", "Whole file", "whole_file"),
    ParakeetMode(
        "chunks_29_0_5",
        "29 s core + 0.5 s context",
        "global_chunks",
        core_seconds=29.0,
        context_seconds=0.5,
    ),
    ParakeetMode(
        "chunks_59_0_5",
        "59 s core + 0.5 s context",
        "global_chunks",
        core_seconds=59.0,
        context_seconds=0.5,
    ),
    ParakeetMode(
        "chunks_119_0_5",
        "119 s core + 0.5 s context",
        "global_chunks",
        core_seconds=119.0,
        context_seconds=0.5,
    ),
)
MODE_BY_ID = {mode.id: mode for mode in PARAKEET_MODES}


@dataclass(frozen=True)
class _WindowArtifact:
    clip_id: str
    window_index: int
    window_count: int
    input_name: str
    input_path: Path
    output_path: Path
    input_sha256: str
    core_start: float
    core_end: float
    decode_start: float
    decode_end: float
    actual_decode_start: float
    actual_decode_duration: float

    @property
    def is_last(self) -> bool:
        return self.window_index == self.window_count - 1

    def manifest_entry(self) -> dict[str, object]:
        return {
            "clip_id": self.clip_id,
            "window_index": self.window_index,
            "window_count": self.window_count,
            "input_name": self.input_name,
            "input_sha256": self.input_sha256,
            "core_start": self.core_start,
            "core_end": self.core_end,
            "decode_start": self.decode_start,
            "decode_end": self.decode_end,
            "actual_decode_start": self.actual_decode_start,
            "actual_decode_duration": self.actual_decode_duration,
        }


@dataclass(frozen=True)
class _CliOutcome:
    command: tuple[str, ...]
    return_code: int
    elapsed_seconds: float
    peak_process_tree_rss_mb: float | None
    stdout: str
    stderr: str
    timed_out: bool

    def to_dict(self, *, redact_temporary_paths: Sequence[Path] = ()) -> dict[str, object]:
        command = list(self.command)
        stdout = self.stdout
        stderr = self.stderr
        for index, path in enumerate(redact_temporary_paths, start=1):
            marker = f"<TEMP_{index}>"
            raw = str(path)
            command = [part.replace(raw, marker) for part in command]
            stdout = stdout.replace(raw, marker)
            stderr = stderr.replace(raw, marker)
        return {
            "command": command,
            "return_code": self.return_code,
            "elapsed_seconds": self.elapsed_seconds,
            "peak_process_tree_rss_mb": self.peak_process_tree_rss_mb,
            "stdout": _bounded_log(stdout),
            "stderr": _bounded_log(stderr),
            "timed_out": self.timed_out,
        }


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_json_atomic(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _write_text_atomic(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(value, encoding="utf-8")
    os.replace(temporary, path)


def _canonical_plan_payload(plan: Mapping[str, Any]) -> dict[str, object]:
    return {
        str(key): value
        for key, value in plan.items()
        if key not in {"created_at_utc", "plan_sha256"}
    }


def _validate_plan_integrity(plan: Mapping[str, Any]) -> None:
    if plan.get("schema_version") != SCHEMA_VERSION:
        raise ParakeetBenchmarkError("Unsupported Parakeet benchmark plan schema")
    wanted = plan.get("plan_sha256")
    if not isinstance(wanted, str) or not wanted:
        raise ParakeetBenchmarkError("Parakeet benchmark plan has no checksum")
    observed = _json_sha256(_canonical_plan_payload(plan))
    if wanted != observed:
        raise ParakeetBenchmarkError("Parakeet benchmark plan checksum mismatch")


def _resolve_binary(value: object) -> Path:
    raw = str(value or "").strip()
    if not raw:
        raise ParakeetBenchmarkError("--nemo-binary is required")
    direct = Path(raw).expanduser()
    resolved_value = (
        str(direct)
        if direct.is_file() or direct.parent != Path(".")
        else shutil.which(raw)
    )
    if not resolved_value:
        raise ParakeetBenchmarkError(f"nemo-speech binary was not found: {raw}")
    resolved = Path(resolved_value).resolve()
    if not resolved.is_file():
        raise ParakeetBenchmarkError(f"nemo-speech binary is not a file: {resolved}")
    if os.name != "nt" and not os.access(resolved, os.X_OK):
        raise ParakeetBenchmarkError(f"nemo-speech binary is not executable: {resolved}")
    return resolved


def _resolve_model(value: object) -> Path:
    raw = str(value or "").strip()
    if not raw:
        raise ParakeetBenchmarkError("--model-path is required")
    resolved = Path(raw).expanduser().resolve()
    if not resolved.is_file():
        raise ParakeetBenchmarkError(f"Parakeet GGUF model was not found: {resolved}")
    if resolved.suffix.casefold() != ".gguf":
        raise ParakeetBenchmarkError("Parakeet model must be a local .gguf file")
    return resolved


def _runtime_provenance(
    *,
    binary: Path,
    model: Path,
    quantization: str,
) -> dict[str, object]:
    return {
        "binary": {
            "path": str(binary),
            "sha256": _sha256(binary),
            "size_bytes": binary.stat().st_size,
        },
        "model": {
            "path": str(model),
            "sha256": _sha256(model),
            "size_bytes": model.stat().st_size,
            "declared_quantization": quantization,
        },
        "runtime": "NVIDIA/NeMo-Speech.cpp directory CLI",
        "model_load_policy": "one shared recognizer per mode/repeat",
    }


def _source_inventory() -> dict[str, dict[str, object]]:
    root = Path(__file__).resolve().parent
    names = (
        "benchmark_parakeet_ab.py",
        "benchmark_context_ab.py",
        "benchmark_ami.py",
        "transcription.py",
        "speaker_turns.py",
        "models.py",
    )
    result: dict[str, dict[str, object]] = {}
    for name in names:
        path = root / name
        if not path.is_file():
            raise ParakeetBenchmarkError(f"Missing benchmark source module: {path}")
        result[name] = {
            "path": str(path),
            "sha256": _sha256(path),
            "size_bytes": path.stat().st_size,
        }
    return result


def _clip_input_fingerprint(context: _ClipContext) -> str:
    return _json_sha256(
        {
            "wav_sha256": context.provenance["wav_sha256"],
            "community_result_sha256": context.provenance[
                "community_result_sha256"
            ],
            "word_files": context.provenance["word_files"],
            "rttm_sha256": context.provenance["rttm_sha256"],
            "community_revision": context.provenance["community_revision"],
            "speaker_assignment_policy_revision": context.provenance[
                "speaker_assignment_policy_revision"
            ],
        }
    )


def _requested_mode_ids(raw: str | None) -> list[str]:
    values = (
        [part.strip() for part in raw.split(",") if part.strip()]
        if raw
        else [mode.id for mode in PARAKEET_MODES]
    )
    if not values:
        raise ParakeetBenchmarkError("At least one Parakeet mode is required")
    duplicates = sorted(value for value in set(values) if values.count(value) > 1)
    if duplicates:
        raise ParakeetBenchmarkError("Duplicate modes: " + ", ".join(duplicates))
    unknown = sorted(set(values) - set(MODE_BY_ID))
    if unknown:
        raise ParakeetBenchmarkError("Unknown modes: " + ", ".join(unknown))
    return values


def prepare_parakeet_plan(args: argparse.Namespace) -> dict[str, object]:
    panel_root = Path(args.panel_root).expanduser().resolve()
    community_root = Path(args.community_results_root).expanduser().resolve()
    output_root = Path(args.output_root).expanduser().resolve()
    if not panel_root.is_dir() or not community_root.is_dir():
        raise ParakeetBenchmarkError("Panel and Community result roots must exist")
    _ensure_separate_roots(panel_root, output_root)
    _ensure_separate_roots(community_root, output_root)

    manifest_path = panel_root / "MANIFEST.json"
    if not manifest_path.is_file():
        raise ParakeetBenchmarkError(f"Missing frozen panel manifest: {manifest_path}")
    manifest = _mapping(_load_json(manifest_path), "MANIFEST.json")
    clips = manifest.get("clips")
    if not isinstance(clips, list):
        raise ParakeetBenchmarkError("MANIFEST.json clips must be a list")
    if args.expected_count is not None and len(clips) != args.expected_count:
        raise ParakeetBenchmarkError(
            f"Expected {args.expected_count} clips, found {len(clips)}"
        )

    binary = _resolve_binary(args.nemo_binary)
    model = _resolve_model(args.model_path)
    mode_ids = _requested_mode_ids(args.modes)
    inventory = _source_inventory()
    items: list[dict[str, object]] = []
    seen_ids: set[str] = set()
    for raw_clip in clips:
        clip = _mapping(raw_clip, "manifest clip")
        context = _load_clip_context(
            panel_root,
            community_root,
            clip,
            expected_revision=args.community_revision,
        )
        if context.clip_id in seen_ids:
            raise ParakeetBenchmarkError(f"Duplicate clip id: {context.clip_id}")
        seen_ids.add(context.clip_id)
        items.append(
            {
                "clip_id": context.clip_id,
                "clip": dict(clip),
                "duration_seconds": context.duration_seconds,
                "input_sha256": _clip_input_fingerprint(context),
                "provenance": context.provenance,
            }
        )

    core: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "purpose": "Parakeet whole-file and context-window A/B",
        "panel_root": str(panel_root),
        "panel_manifest": str(manifest_path),
        "panel_manifest_sha256": _sha256(manifest_path),
        "community_results_root": str(community_root),
        "output_root": str(output_root),
        "source_dataset": manifest.get("dataset"),
        "expected_community_revision": args.community_revision,
        "modes": [MODE_BY_ID[mode_id].to_dict() for mode_id in mode_ids],
        "repeats": args.repeats,
        "settings": {
            "language": args.language,
            "device": "cpu",
            "concurrency": args.concurrency,
            "model_quantization": args.model_quantization,
            "der_collar_seconds": args.collar,
            "der_ignore_overlap": not args.score_overlap,
            "timeout_seconds": args.timeout_seconds,
        },
        "runtime_provenance": _runtime_provenance(
            binary=binary,
            model=model,
            quantization=args.model_quantization,
        ),
        "source_inventory": inventory,
        "source_inventory_sha256": _json_sha256(inventory),
        "items": items,
    }
    plan = {
        **core,
        "plan_sha256": _json_sha256(core),
        "created_at_utc": _utc_now(),
    }
    plan_path = output_root / PLAN_FILENAME
    if plan_path.exists():
        existing = _mapping(_load_json(plan_path), PLAN_FILENAME)
        _validate_plan_integrity(existing)
        if existing.get("plan_sha256") != plan["plan_sha256"]:
            raise ParakeetBenchmarkError(
                f"Existing plan differs: {plan_path}; use a new output root"
            )
        return dict(existing)
    output_root.mkdir(parents=True, exist_ok=True)
    _write_json_atomic(plan_path, plan)
    return plan


def _load_verified_contexts(
    plan: Mapping[str, Any],
) -> tuple[_ClipContext, ...]:
    panel_root = Path(str(plan["panel_root"])).resolve()
    community_root = Path(str(plan["community_results_root"])).resolve()
    manifest_path = Path(str(plan["panel_manifest"])).resolve()
    if _sha256(manifest_path) != plan.get("panel_manifest_sha256"):
        raise ParakeetBenchmarkError("Frozen panel manifest changed after planning")
    current_inventory = _source_inventory()
    if _json_sha256(current_inventory) != plan.get("source_inventory_sha256"):
        raise ParakeetBenchmarkError("Benchmark source inventory changed after planning")

    contexts: list[_ClipContext] = []
    raw_items = plan.get("items")
    if not isinstance(raw_items, list):
        raise ParakeetBenchmarkError("Plan items must be a list")
    for index, raw_item in enumerate(raw_items):
        item = _mapping(raw_item, f"plan.items[{index}]")
        clip = _mapping(item.get("clip"), f"plan.items[{index}].clip")
        context = _load_clip_context(
            panel_root,
            community_root,
            clip,
            expected_revision=str(plan["expected_community_revision"]),
        )
        if context.clip_id != item.get("clip_id"):
            raise ParakeetBenchmarkError("Frozen clip id changed after planning")
        if _clip_input_fingerprint(context) != item.get("input_sha256"):
            raise ParakeetBenchmarkError(
                f"Frozen benchmark inputs changed for {context.clip_id}"
            )
        contexts.append(context)
    return tuple(contexts)


def _validate_runtime(plan: Mapping[str, Any]) -> tuple[Path, Path]:
    planned = _mapping(plan.get("runtime_provenance"), "runtime_provenance")
    binary_entry = _mapping(planned.get("binary"), "runtime_provenance.binary")
    model_entry = _mapping(planned.get("model"), "runtime_provenance.model")
    binary = _resolve_binary(binary_entry.get("path"))
    model = _resolve_model(model_entry.get("path"))
    observed = _runtime_provenance(
        binary=binary,
        model=model,
        quantization=str(model_entry.get("declared_quantization")),
    )
    if _json_sha256(observed) != _json_sha256(planned):
        raise ParakeetBenchmarkError("Parakeet model or nemo-speech binary changed")
    return binary, model


def _slug(value: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("._")
    return normalized[:80] or "clip"


def _write_wav_window(
    source_path: Path,
    destination: Path,
    *,
    decode_start: float,
    decode_end: float,
) -> tuple[float, float]:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(source_path), "rb") as source:
        sample_rate = source.getframerate()
        frame_count = source.getnframes()
        if sample_rate <= 0 or frame_count <= 0:
            raise ParakeetBenchmarkError(f"Invalid source WAV: {source_path}")
        if source.getcomptype() != "NONE":
            raise ParakeetBenchmarkError(
                f"Compressed source WAV is unsupported: {source_path}"
            )
        start_frame = max(0, min(frame_count, round(decode_start * sample_rate)))
        end_frame = max(start_frame, min(frame_count, round(decode_end * sample_rate)))
        if end_frame <= start_frame:
            raise ParakeetBenchmarkError(
                f"Empty WAV window {decode_start:.3f}-{decode_end:.3f}: {source_path}"
            )
        source.setpos(start_frame)
        pcm_bytes = source.readframes(end_frame - start_frame)
        channels = source.getnchannels()
        sample_width = source.getsampwidth()
    with wave.open(str(destination), "wb") as target:
        target.setnchannels(channels)
        target.setsampwidth(sample_width)
        target.setframerate(sample_rate)
        target.writeframes(pcm_bytes)
    return start_frame / sample_rate, (end_frame - start_frame) / sample_rate


def _mode_windows(context: _ClipContext, mode: ParakeetMode) -> tuple[object, ...]:
    try:
        from .transcription import (
            TimedMediaDecodeWindow,
            build_chunked_timed_media_windows,
        )
    except ImportError:  # pragma: no cover
        from pretty_listener.transcription import (
            TimedMediaDecodeWindow,
            build_chunked_timed_media_windows,
        )

    if mode.strategy == "whole_file":
        return (
            TimedMediaDecodeWindow(
                core_start=0.0,
                core_end=context.duration_seconds,
                decode_start=0.0,
                decode_end=context.duration_seconds,
            ),
        )
    if mode.strategy == "global_chunks" and mode.core_seconds is not None:
        if mode.core_seconds + (2.0 * mode.context_seconds) <= 30.0:
            # Preserve the production Whisper-window implementation exactly
            # for the existing 29+0.5 mode.
            return build_chunked_timed_media_windows(
                context.duration_seconds,
                core_seconds=mode.core_seconds,
                context_seconds=mode.context_seconds,
            )
        # NeMo-Speech's offline Parakeet runner accepts full utterances beyond
        # Whisper's 30-second window.  Build the two long benchmark geometries
        # locally so production decoding constraints remain unchanged.
        windows: list[object] = []
        core_start = 0.0
        while core_start < context.duration_seconds:
            core_end = min(
                context.duration_seconds,
                core_start + mode.core_seconds,
            )
            windows.append(
                TimedMediaDecodeWindow(
                    core_start=core_start,
                    core_end=core_end,
                    decode_start=max(0.0, core_start - mode.context_seconds),
                    decode_end=min(
                        context.duration_seconds,
                        core_end + mode.context_seconds,
                    ),
                )
            )
            core_start = core_end
        return tuple(windows)
    raise ParakeetBenchmarkError(f"Unsupported Parakeet mode: {mode.id}")


def _create_batch_inputs(
    contexts: Sequence[_ClipContext],
    mode: ParakeetMode,
    input_dir: Path,
    output_dir: Path,
) -> tuple[dict[str, tuple[_WindowArtifact, ...]], list[dict[str, object]]]:
    by_clip: dict[str, tuple[_WindowArtifact, ...]] = {}
    manifest: list[dict[str, object]] = []
    for clip_index, context in enumerate(contexts):
        windows = _mode_windows(context, mode)
        artifacts: list[_WindowArtifact] = []
        for window_index, window in enumerate(windows):
            input_name = (
                f"{clip_index:04d}__{_slug(context.clip_id)}"
                f"__w{window_index:04d}.wav"
            )
            input_path = input_dir / input_name
            output_path = output_dir / Path(input_name).with_suffix(".json")
            decode_start = float(getattr(window, "decode_start"))
            decode_end = float(getattr(window, "decode_end"))
            actual_start, actual_duration = _write_wav_window(
                context.wav_path,
                input_path,
                decode_start=decode_start,
                decode_end=decode_end,
            )
            artifact = _WindowArtifact(
                clip_id=context.clip_id,
                window_index=window_index,
                window_count=len(windows),
                input_name=input_name,
                input_path=input_path,
                output_path=output_path,
                input_sha256=_sha256(input_path),
                core_start=float(getattr(window, "core_start")),
                core_end=float(getattr(window, "core_end")),
                decode_start=decode_start,
                decode_end=decode_end,
                actual_decode_start=actual_start,
                actual_decode_duration=actual_duration,
            )
            artifacts.append(artifact)
            manifest.append(artifact.manifest_entry())
        if not artifacts:
            raise ParakeetBenchmarkError(
                f"Mode {mode.id} generated no windows for {context.clip_id}"
            )
        by_clip[context.clip_id] = tuple(artifacts)
    return by_clip, manifest


def _read_rss_mb(pid: int) -> float | None:
    try:
        for line in Path(f"/proc/{pid}/status").read_text(
            encoding="utf-8"
        ).splitlines():
            if line.startswith("VmRSS:"):
                return float(line.split()[1]) / 1024.0
    except (OSError, ValueError, IndexError):
        return None
    return None


def _child_pids(pid: int) -> tuple[int, ...]:
    try:
        value = Path(f"/proc/{pid}/task/{pid}/children").read_text(
            encoding="ascii"
        )
        return tuple(int(part) for part in value.split())
    except (OSError, ValueError):
        return ()


def _process_tree_rss_mb(root_pid: int) -> float | None:
    pending = [root_pid]
    seen: set[int] = set()
    total = 0.0
    measured = False
    while pending:
        pid = pending.pop()
        if pid in seen:
            continue
        seen.add(pid)
        value = _read_rss_mb(pid)
        if value is not None:
            total += value
            measured = True
        pending.extend(_child_pids(pid))
    return total if measured else None


def _terminate_process_group(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGTERM)
        else:  # pragma: no cover - Windows benchmark host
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
        process.wait()


def _run_cli(
    command: Sequence[str],
    *,
    timeout_seconds: float,
    work_dir: Path,
) -> _CliOutcome:
    stdout_path = work_dir / "nemo-speech.stdout"
    stderr_path = work_dir / "nemo-speech.stderr"
    started = time.monotonic()
    peak: float | None = None
    timed_out = False
    with stdout_path.open("wb") as stdout_handle, stderr_path.open("wb") as stderr_handle:
        process = subprocess.Popen(
            list(command),
            stdin=subprocess.DEVNULL,
            stdout=stdout_handle,
            stderr=stderr_handle,
            start_new_session=(os.name == "posix"),
        )
        while process.poll() is None:
            rss = _process_tree_rss_mb(process.pid)
            if rss is not None:
                peak = max(peak or rss, rss)
            if time.monotonic() - started > timeout_seconds:
                timed_out = True
                _terminate_process_group(process)
                break
            time.sleep(0.02)
        return_code = process.wait()
    elapsed = time.monotonic() - started
    return _CliOutcome(
        command=tuple(command),
        return_code=return_code,
        elapsed_seconds=elapsed,
        peak_process_tree_rss_mb=peak,
        stdout=stdout_path.read_text(encoding="utf-8", errors="replace"),
        stderr=stderr_path.read_text(encoding="utf-8", errors="replace"),
        timed_out=timed_out,
    )


def _bounded_log(value: str, maximum: int = 65_536) -> str:
    if len(value) <= maximum:
        return value
    return "<TRUNCATED>\n" + value[-maximum:]


def _finite_json_number(value: object, context: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ParakeetBenchmarkError(f"{context} must be numeric")
    number = float(value)
    if not math.isfinite(number):
        raise ParakeetBenchmarkError(f"{context} must be finite")
    return number


_ATTACHING_PUNCTUATION = frozenset(".,!?;:%)]}\u201d\u2019")


def _attribution_word_text(value: object, context: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ParakeetBenchmarkError(f"{context} must be non-empty text")
    if value[0].isspace() or value.lstrip()[0] in _ATTACHING_PUNCTUATION:
        return value
    # attribute_timed_media joins Whisper-style word pieces without inserting
    # spaces.  NeMo JSON words do not carry Whisper's leading whitespace.
    return " " + value


def _parse_window_output(
    artifact: _WindowArtifact,
    *,
    media_duration: float,
) -> tuple[list[object], tuple[str, ...]]:
    try:
        from .transcription import TimedWordToken, _OwnedWindowWord
    except ImportError:  # pragma: no cover
        from pretty_listener.transcription import TimedWordToken, _OwnedWindowWord

    if not artifact.output_path.is_file():
        raise ParakeetBenchmarkError(
            f"nemo-speech did not create {artifact.output_path.name}"
        )
    value = _mapping(
        _load_json(artifact.output_path),
        f"nemo-speech output {artifact.output_path.name}",
    )
    source_value = value.get("file")
    if source_value is not None:
        if not isinstance(source_value, str) or (
            Path(source_value).expanduser().resolve() != artifact.input_path.resolve()
        ):
            raise ParakeetBenchmarkError(
                f"nemo-speech output {artifact.output_path.name} belongs to "
                "another input window"
            )
    raw_words = value.get("words")
    if not isinstance(raw_words, list):
        raise ParakeetBenchmarkError(
            f"nemo-speech output {artifact.output_path.name} has no words array"
        )
    text = value.get("text", "")
    if not isinstance(text, str):
        raise ParakeetBenchmarkError(
            f"nemo-speech output {artifact.output_path.name} has invalid text"
        )
    if text.strip() and not raw_words:
        raise ParakeetBenchmarkError(
            f"nemo-speech returned text without word timestamps for "
            f"{artifact.input_name}"
        )
    languages_value = value.get("languages", [])
    if not isinstance(languages_value, list) or any(
        not isinstance(language, str) for language in languages_value
    ):
        raise ParakeetBenchmarkError(
            f"nemo-speech output {artifact.output_path.name} has invalid languages"
        )

    owned: list[object] = []
    for word_index, raw_word in enumerate(raw_words):
        word = _mapping(
            raw_word,
            f"{artifact.output_path.name}.words[{word_index}]",
        )
        started_at = _finite_json_number(
            word.get("start"),
            f"{artifact.output_path.name}.words[{word_index}].start",
        )
        ended_at = _finite_json_number(
            word.get("end"),
            f"{artifact.output_path.name}.words[{word_index}].end",
        )
        if (
            started_at < -TIMESTAMP_TOLERANCE_SECONDS
            or ended_at < started_at
            or ended_at
            > (
                artifact.actual_decode_duration
                + TDT_TERMINAL_OVERRUN_TOLERANCE_SECONDS
            )
        ):
            raise ParakeetBenchmarkError(
                f"nemo-speech returned an out-of-window timestamp for "
                f"{artifact.input_name} word {word_index}"
            )
        local_start = min(
            artifact.actual_decode_duration,
            max(0.0, started_at),
        )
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
                    text=_attribution_word_text(
                        word.get("word"),
                        f"{artifact.output_path.name}.words[{word_index}].word",
                    ),
                ),
                window_index=artifact.window_index,
                word_index=word_index,
                core_start=artifact.core_start,
                core_end=artifact.core_end,
            )
        )
    return owned, tuple(str(language) for language in languages_value)


def _decode_clip_outputs(
    context: _ClipContext,
    artifacts: Sequence[_WindowArtifact],
    *,
    language: str,
    recognized_at: float,
) -> tuple[object, tuple[str, ...]]:
    try:
        from .transcription import (
            TimedWordTranscript,
            _deduplicate_owned_window_words,
        )
    except ImportError:  # pragma: no cover
        from pretty_listener.transcription import (
            TimedWordTranscript,
            _deduplicate_owned_window_words,
        )

    candidates: list[object] = []
    returned_languages: list[str] = []
    for artifact in artifacts:
        words, languages = _parse_window_output(
            artifact,
            media_duration=context.duration_seconds,
        )
        candidates.extend(words)
        for returned in languages:
            if returned not in returned_languages:
                returned_languages.append(returned)
    deduplicated = _deduplicate_owned_window_words(candidates)
    transcript = TimedWordTranscript(
        audio_path=str(context.wav_path),
        duration_seconds=context.duration_seconds,
        words=tuple(candidate.token for candidate in deduplicated),
        recognized_at=recognized_at,
        language=language,
        language_probability=None,
    )
    # Serialization invokes the production transcript validator.
    transcript.to_dict()
    return transcript, tuple(returned_languages)


def _score_clip(
    context: _ClipContext,
    artifacts: Sequence[_WindowArtifact],
    transcript: object,
    *,
    mode: ParakeetMode,
    collar_seconds: float,
    ignore_overlap_for_der: bool,
) -> dict[str, object]:
    try:
        from .transcription import attribute_timed_media
    except ImportError:  # pragma: no cover
        from pretty_listener.transcription import attribute_timed_media

    started = time.monotonic()
    results = attribute_timed_media(context.turns, transcript)
    windows = _mode_windows(context, mode)
    unit_texts = _window_unit_texts(transcript, windows)
    metrics = score_hypothesis(
        reference_words=context.reference_words,
        reference_segments=context.reference_segments,
        hypothesis_results=results,
        duration_seconds=context.duration_seconds,
        exclusive_turns=context.exclusive_segments,
        decode_core_boundaries=[
            artifact.core_end for artifact in artifacts[:-1]
        ],
        decode_unit_texts=unit_texts,
        collar_seconds=collar_seconds,
        ignore_overlap_for_der=ignore_overlap_for_der,
    )
    return {
        "metrics": metrics,
        "scoring_seconds": time.monotonic() - started,
        "timed_word_transcript": transcript.to_dict(),
        "hypothesis": {
            "utterance_count": len(results),
            "text_sha256": _json_sha256(
                [str(getattr(result, "text", "")) for result in results]
            ),
            "utterances": [
                {
                    "started_at": float(getattr(result, "started_at")),
                    "ended_at": float(getattr(result, "ended_at")),
                    "speaker": _result_speaker(result),
                    "text": str(getattr(result, "text", "")),
                    "language": getattr(result, "language", None),
                    "language_probability": getattr(
                        result, "language_probability", None
                    ),
                }
                for result in results
            ],
        },
    }


def _receipt_path(output_root: Path, mode_id: str, repeat: int) -> Path:
    return output_root / "receipts" / mode_id / f"repeat-{repeat}.json"


def _batch_invocation_sha(
    plan: Mapping[str, Any], mode_id: str, repeat: int
) -> str:
    items = plan.get("items")
    if not isinstance(items, list):
        raise ParakeetBenchmarkError("Plan items must be a list")
    return _json_sha256(
        {
            "plan_sha256": plan["plan_sha256"],
            "mode_id": mode_id,
            "repeat": repeat,
            "inputs": [
                {
                    "clip_id": _mapping(item, "plan item")["clip_id"],
                    "input_sha256": _mapping(item, "plan item")["input_sha256"],
                }
                for item in items
            ],
        }
    )


def _matching_receipt(
    path: Path,
    invocation_sha256: str,
    *,
    retry_errors: bool,
) -> dict[str, object] | None:
    if not path.is_file():
        return None
    receipt = dict(_mapping(_load_json(path), f"receipt {path}"))
    if receipt.get("schema_version") != SCHEMA_VERSION:
        raise ParakeetBenchmarkError(f"Invalid receipt schema: {path}")
    if receipt.get("invocation_sha256") != invocation_sha256:
        raise ParakeetBenchmarkError(f"Receipt invocation mismatch: {path}")
    if retry_errors and receipt.get("status") != "ok":
        return None
    return receipt


def _cli_command(
    *,
    binary: Path,
    model: Path,
    input_dir: Path,
    output_dir: Path,
    language: str,
    concurrency: int,
) -> list[str]:
    return [
        str(binary),
        "transcribe",
        str(input_dir),
        "--model",
        str(model),
        "--output-dir",
        str(output_dir),
        "--concurrency",
        str(concurrency),
        "--format",
        "json",
        "--word-times",
        "--language",
        language,
        "--device",
        "cpu",
    ]


def _run_batch(
    plan: Mapping[str, Any],
    contexts: Sequence[_ClipContext],
    *,
    binary: Path,
    model: Path,
    mode: ParakeetMode,
    repeat: int,
    invocation_sha256: str,
) -> dict[str, object]:
    settings = _mapping(plan["settings"], "plan.settings")
    core: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "invocation_sha256": invocation_sha256,
        "plan_sha256": plan["plan_sha256"],
        "mode_id": mode.id,
        "mode": mode.to_dict(),
        "repeat": repeat,
        "runtime_provenance": plan["runtime_provenance"],
        "source_inventory_sha256": plan["source_inventory_sha256"],
    }
    with tempfile.TemporaryDirectory(
        prefix=f"pretty-listener-parakeet-{mode.id}-r{repeat}-"
    ) as temp_value:
        work_dir = Path(temp_value)
        input_dir = work_dir / "inputs"
        output_dir = work_dir / "outputs"
        input_dir.mkdir()
        output_dir.mkdir()
        cli_outcome: _CliOutcome | None = None
        manifest: list[dict[str, object]] = []
        try:
            artifacts_by_clip, manifest = _create_batch_inputs(
                contexts,
                mode,
                input_dir,
                output_dir,
            )
            input_manifest_sha256 = _json_sha256(manifest)
            command = _cli_command(
                binary=binary,
                model=model,
                input_dir=input_dir,
                output_dir=output_dir,
                language=str(settings["language"]),
                concurrency=int(settings["concurrency"]),
            )
            cli_outcome = _run_cli(
                command,
                timeout_seconds=float(settings["timeout_seconds"]),
                work_dir=work_dir,
            )
            cli_record = cli_outcome.to_dict(
                redact_temporary_paths=(input_dir, output_dir, work_dir)
            )
            if cli_outcome.timed_out:
                raise ParakeetBenchmarkError("nemo-speech timed out")
            if cli_outcome.return_code != 0:
                raise ParakeetBenchmarkError(
                    f"nemo-speech exited with status {cli_outcome.return_code}"
                )
            expected_outputs = {
                artifact.output_path.resolve()
                for artifacts in artifacts_by_clip.values()
                for artifact in artifacts
            }
            observed_outputs = {
                path.resolve() for path in output_dir.rglob("*.json")
            }
            if observed_outputs != expected_outputs:
                missing = sorted(path.name for path in expected_outputs - observed_outputs)
                extra = sorted(path.name for path in observed_outputs - expected_outputs)
                raise ParakeetBenchmarkError(
                    "nemo-speech output set mismatch; "
                    f"missing={missing}, extra={extra}"
                )

            completed_epoch = time.time()
            clip_results: list[dict[str, object]] = []
            total_decoded_seconds = 0.0
            for context in contexts:
                artifacts = artifacts_by_clip[context.clip_id]
                decoded_seconds = sum(
                    artifact.actual_decode_duration for artifact in artifacts
                )
                total_decoded_seconds += decoded_seconds
                transcript, returned_languages = _decode_clip_outputs(
                    context,
                    artifacts,
                    language=str(settings["language"]),
                    recognized_at=completed_epoch,
                )
                scored = _score_clip(
                    context,
                    artifacts,
                    transcript,
                    mode=mode,
                    collar_seconds=float(settings["der_collar_seconds"]),
                    ignore_overlap_for_der=bool(settings["der_ignore_overlap"]),
                )
                clip_results.append(
                    {
                        "clip_id": context.clip_id,
                        "meeting_id": context.meeting_id,
                        "duration_seconds": context.duration_seconds,
                        "input_sha256": _clip_input_fingerprint(context),
                        "provenance": context.provenance,
                        "input_windows": [
                            artifact.manifest_entry() for artifact in artifacts
                        ],
                        "input_window_manifest_sha256": _json_sha256(
                            [artifact.manifest_entry() for artifact in artifacts]
                        ),
                        "decoded_seconds": decoded_seconds,
                        "returned_languages": list(returned_languages),
                        **scored,
                    }
                )
            audio_seconds = sum(context.duration_seconds for context in contexts)
            return {
                **core,
                "status": "ok",
                "input_window_count": len(manifest),
                "input_window_manifest_sha256": input_manifest_sha256,
                "input_windows": manifest,
                "cli": cli_record,
                "timing": {
                    "elapsed_seconds": cli_outcome.elapsed_seconds,
                    "audio_seconds": audio_seconds,
                    "decoded_seconds": total_decoded_seconds,
                    "rtf": (
                        cli_outcome.elapsed_seconds / audio_seconds
                        if audio_seconds
                        else None
                    ),
                    "decoded_rtf": (
                        cli_outcome.elapsed_seconds / total_decoded_seconds
                        if total_decoded_seconds
                        else None
                    ),
                    "decode_expansion": (
                        total_decoded_seconds / audio_seconds
                        if audio_seconds
                        else None
                    ),
                    "peak_process_tree_rss_mb": (
                        cli_outcome.peak_process_tree_rss_mb
                    ),
                    "scoring_seconds": sum(
                        float(result["scoring_seconds"])
                        for result in clip_results
                    ),
                },
                "clips": clip_results,
                "completed_at_utc": _utc_now(),
            }
        except Exception as exc:
            cli_record = (
                None
                if cli_outcome is None
                else cli_outcome.to_dict(
                    redact_temporary_paths=(input_dir, output_dir, work_dir)
                )
            )
            return {
                **core,
                "status": "error",
                "input_window_count": len(manifest),
                "input_window_manifest_sha256": (
                    _json_sha256(manifest) if manifest else None
                ),
                "cli": cli_record,
                "error": {"type": type(exc).__name__, "message": str(exc)},
                "partial_transcript_discarded": True,
                "completed_at_utc": _utc_now(),
            }


def run_parakeet_plan(
    args: argparse.Namespace,
    plan: Mapping[str, Any],
) -> list[dict[str, object]]:
    _validate_plan_integrity(plan)
    binary, model = _validate_runtime(plan)
    contexts = _load_verified_contexts(plan)
    output_root = Path(str(plan["output_root"])).resolve()
    modes = [
        str(_mapping(raw_mode, "plan mode")["id"])
        for raw_mode in plan["modes"]
    ]
    receipts: list[dict[str, object]] = []
    pending_run_count = 0
    for repeat in range(1, int(plan["repeats"]) + 1):
        for mode_id in modes:
            invocation_sha256 = _batch_invocation_sha(plan, mode_id, repeat)
            path = _receipt_path(output_root, mode_id, repeat)
            existing = _matching_receipt(
                path,
                invocation_sha256,
                retry_errors=bool(args.retry_errors),
            )
            if existing is not None:
                receipts.append(existing)
                continue
            if args.max_batches is not None and pending_run_count >= args.max_batches:
                continue
            pending_run_count += 1
            receipt = _run_batch(
                plan,
                contexts,
                binary=binary,
                model=model,
                mode=MODE_BY_ID[mode_id],
                repeat=repeat,
                invocation_sha256=invocation_sha256,
            )
            _write_json_atomic(path, receipt)
            receipts.append(receipt)

    # Include previously completed expected receipts skipped by --max-batches.
    indexed = {
        (str(receipt["mode_id"]), int(receipt["repeat"])): receipt
        for receipt in receipts
    }
    for repeat in range(1, int(plan["repeats"]) + 1):
        for mode_id in modes:
            key = (mode_id, repeat)
            if key in indexed:
                continue
            path = _receipt_path(output_root, mode_id, repeat)
            if path.is_file():
                receipt = dict(_mapping(_load_json(path), f"receipt {path}"))
                indexed[key] = receipt
    return [indexed[key] for key in sorted(indexed, key=lambda item: (item[1], item[0]))]


def _flatten_successful_runs(
    receipts: Sequence[Mapping[str, Any]],
) -> list[dict[str, object]]:
    runs: list[dict[str, object]] = []
    for receipt in receipts:
        if receipt.get("status") != "ok":
            continue
        timing = _mapping(receipt.get("timing"), "receipt.timing")
        clips = receipt.get("clips")
        if not isinstance(clips, list):
            raise ParakeetBenchmarkError("Successful receipt has no clips")
        total_decoded = float(timing["decoded_seconds"])
        for raw_clip in clips:
            clip = _mapping(raw_clip, "receipt clip")
            decoded = float(clip["decoded_seconds"])
            allocation = decoded / total_decoded if total_decoded else 0.0
            runs.append(
                {
                    "status": "ok",
                    "mode_id": receipt["mode_id"],
                    "clip_id": clip["clip_id"],
                    "duration_seconds": clip["duration_seconds"],
                    "metrics": clip["metrics"],
                    "timing": {
                        "elapsed_seconds": float(timing["elapsed_seconds"])
                        * allocation,
                        "decoded_seconds": decoded,
                        "peak_rss_mb": timing.get("peak_process_tree_rss_mb"),
                        "peak_rss_delta_mb": None,
                        "scoring_seconds": clip.get("scoring_seconds", 0.0),
                    },
                }
            )
    return runs


def _aggregate_parakeet_runs(
    runs: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, object]]:
    """Reuse context scoring aggregation without restricting Parakeet mode IDs."""

    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for run in runs:
        if run.get("status") != "ok":
            continue
        mode_id = str(run.get("mode_id"))
        if mode_id not in MODE_BY_ID:
            raise ParakeetBenchmarkError(f"Unknown successful mode: {mode_id}")
        grouped.setdefault(mode_id, []).append(run)

    aggregate: dict[str, dict[str, object]] = {}
    for mode_id, rows in grouped.items():
        mode = MODE_BY_ID[mode_id]
        # benchmark_context_ab's aggregator only consults its own mode table to
        # render metadata.  Metrics are mode-agnostic, so aggregate under an
        # equivalent existing strategy ID and restore the exact Parakeet mode.
        proxy_id = (
            "whole_file" if mode.strategy == "whole_file" else "chunks_29_0_5"
        )
        proxy_rows = [{**row, "mode_id": proxy_id} for row in rows]
        proxy_aggregate = aggregate_context_runs(proxy_rows)
        aggregated = dict(proxy_aggregate[proxy_id])
        aggregated["mode"] = mode.to_dict()
        aggregate[mode_id] = aggregated
    return aggregate


def _selection(aggregate: Mapping[str, Mapping[str, Any]]) -> dict[str, object]:
    if not aggregate:
        return {"selected_mode": None, "reason": "no successful complete modes"}
    ranked = sorted(
        aggregate,
        key=lambda mode_id: (
            float(_mapping(aggregate[mode_id]["wer"], "wer")["error_rate"]),
            float(_mapping(aggregate[mode_id]["timing"], "timing")["rtf"]),
        ),
    )
    best_wer = float(_mapping(aggregate[ranked[0]]["wer"], "wer")["error_rate"])
    near_ties = [
        mode_id
        for mode_id in ranked
        if float(_mapping(aggregate[mode_id]["wer"], "wer")["error_rate"])
        <= best_wer + 0.0025
    ]
    selected = min(
        near_ties,
        key=lambda mode_id: float(
            _mapping(aggregate[mode_id]["timing"], "timing")["rtf"]
        ),
    )
    deltas: dict[str, object] = {}
    if "whole_file" in aggregate and "chunks_29_0_5" in aggregate:
        whole = aggregate["whole_file"]
        chunks = aggregate["chunks_29_0_5"]
        deltas = {
            "chunks_minus_whole_wer_points": float(
                _mapping(chunks["wer"], "chunks.wer")["error_rate"]
            )
            - float(_mapping(whole["wer"], "whole.wer")["error_rate"]),
            "chunks_minus_whole_cpwer_points": float(
                _mapping(chunks["cpwer"], "chunks.cpwer")["error_rate"]
            )
            - float(_mapping(whole["cpwer"], "whole.cpwer")["error_rate"]),
            "chunks_minus_whole_ui_der_points": float(
                _mapping(chunks["ui_diarization"], "chunks.ui")["error_rate"]
            )
            - float(_mapping(whole["ui_diarization"], "whole.ui")["error_rate"]),
            "chunks_rtf_ratio": float(
                _mapping(chunks["timing"], "chunks.timing")["rtf"]
            )
            / float(_mapping(whole["timing"], "whole.timing")["rtf"]),
        }
    return {
        "selected_mode": selected,
        "policy": (
            "minimum aggregate WER; within 0.25 percentage points choose lower RTF"
        ),
        "near_tie_wer_points": 0.0025,
        "ranked_modes": ranked,
        "paired_deltas": deltas,
    }


def build_parakeet_summary(
    plan: Mapping[str, Any],
    receipts: Sequence[Mapping[str, Any]],
) -> dict[str, object]:
    expected = len(plan["modes"]) * int(plan["repeats"])
    successful = [receipt for receipt in receipts if receipt.get("status") == "ok"]
    failed = [receipt for receipt in receipts if receipt.get("status") != "ok"]
    aggregate = _aggregate_parakeet_runs(_flatten_successful_runs(successful))
    expected_mode_runs = int(plan["repeats"])
    complete_modes = [
        mode_id
        for mode_id in (
            str(_mapping(mode, "plan mode")["id"]) for mode in plan["modes"]
        )
        if sum(
            receipt.get("status") == "ok" and receipt.get("mode_id") == mode_id
            for receipt in receipts
        )
        == expected_mode_runs
    ]
    complete_aggregate = {
        mode_id: aggregate[mode_id]
        for mode_id in complete_modes
        if mode_id in aggregate
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "plan_sha256": plan["plan_sha256"],
        "generated_at_utc": _utc_now(),
        "expected_batches": expected,
        "receipt_count": len(receipts),
        "successful_batches": len(successful),
        "failed_batches": len(failed),
        "complete": len(receipts) == expected and len(successful) == expected,
        "complete_modes": complete_modes,
        "runtime_provenance": plan["runtime_provenance"],
        "source_inventory_sha256": plan["source_inventory_sha256"],
        "aggregate": aggregate,
        "selection": _selection(complete_aggregate),
        "failures": [
            {
                "mode_id": receipt.get("mode_id"),
                "repeat": receipt.get("repeat"),
                "error": receipt.get("error"),
            }
            for receipt in failed
        ],
    }


def _percentage(value: object) -> str:
    if value is None:
        return "n/a"
    return f"{100.0 * float(value):.2f}%"


def markdown_report(summary: Mapping[str, Any]) -> str:
    lines = [
        "# Parakeet A/B benchmark",
        "",
        f"Batches: **{summary['successful_batches']}/{summary['expected_batches']}**; "
        f"complete: **{str(summary['complete']).lower()}**.",
        "",
        "| Mode | WER | S / D / I | cpWER | UI DER | RTF | Peak process-tree RSS |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    aggregate = _mapping(summary.get("aggregate", {}), "summary.aggregate")
    for mode in PARAKEET_MODES:
        if mode.id not in aggregate:
            continue
        result = _mapping(aggregate[mode.id], mode.id)
        wer = _mapping(result["wer"], f"{mode.id}.wer")
        cpwer = _mapping(result["cpwer"], f"{mode.id}.cpwer")
        ui = _mapping(result["ui_diarization"], f"{mode.id}.ui")
        timing = _mapping(result["timing"], f"{mode.id}.timing")
        rss = timing.get("peak_rss_mb")
        lines.append(
            f"| {mode.label} | {_percentage(wer['error_rate'])} | "
            f"{wer['substitutions']} / {wer['deletions']} / {wer['insertions']} | "
            f"{_percentage(cpwer['error_rate'])} | "
            f"{_percentage(ui['error_rate'])} | {float(timing['rtf']):.3f} | "
            f"{('n/a' if rss is None else f'{float(rss):.1f} MB')} |"
        )
    selection = _mapping(summary.get("selection", {}), "selection")
    lines.extend(
        [
            "",
            "Selected mode: " + str(selection.get("selected_mode") or "none") + ".",
            "",
            "Selection policy: " + str(selection.get("policy") or "n/a") + ".",
        ]
    )
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "A/B Parakeet through the official nemo-speech directory CLI on "
            "frozen Community-1 timelines."
        )
    )
    parser.add_argument("--panel-root", required=True)
    parser.add_argument("--community-results-root", required=True)
    parser.add_argument("--output-root", required=True)
    parser.add_argument("--nemo-binary", default="nemo-speech")
    parser.add_argument("--model-path", required=True)
    parser.add_argument("--model-quantization", default="q8_0")
    parser.add_argument("--expected-count", type=int, default=15)
    parser.add_argument("--repeats", type=int, default=DEFAULT_REPEATS)
    parser.add_argument(
        "--modes",
        default="whole_file,chunks_29_0_5",
        help=(
            "Comma-separated subset of whole_file,chunks_29_0_5,"
            "chunks_59_0_5,chunks_119_0_5"
        ),
    )
    parser.add_argument("--language", default="en")
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--collar", type=float, default=0.25)
    parser.add_argument("--score-overlap", action="store_true")
    parser.add_argument("--community-revision", default=DEFAULT_COMMUNITY_REVISION)
    parser.add_argument(
        "--timeout-seconds", type=float, default=DEFAULT_TIMEOUT_SECONDS
    )
    parser.add_argument("--retry-errors", action="store_true")
    parser.add_argument("--max-batches", type=int)
    parser.add_argument("--prepare-only", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.repeats <= 0:
        parser.error("--repeats must be positive")
    if args.expected_count is not None and args.expected_count <= 0:
        parser.error("--expected-count must be positive")
    if args.concurrency <= 0:
        parser.error("--concurrency must be positive")
    if args.timeout_seconds <= 0.0:
        parser.error("--timeout-seconds must be positive")
    if args.max_batches is not None and args.max_batches <= 0:
        parser.error("--max-batches must be positive")
    try:
        plan = prepare_parakeet_plan(args)
        if args.prepare_only:
            print(Path(str(plan["output_root"])) / PLAN_FILENAME)
            return 0
        receipts = run_parakeet_plan(args, plan)
        summary = build_parakeet_summary(plan, receipts)
        output_root = Path(str(plan["output_root"]))
        _write_json_atomic(output_root / SUMMARY_FILENAME, summary)
        _write_text_atomic(output_root / REPORT_FILENAME, markdown_report(summary))
        print(
            f"Parakeet A/B: {summary['successful_batches']}/"
            f"{summary['expected_batches']} successful; "
            f"complete={summary['complete']}"
        )
        print(output_root / REPORT_FILENAME)
        return 0 if summary["failed_batches"] == 0 else 2
    except (ParakeetBenchmarkError, FileNotFoundError, ValueError, wave.Error) as exc:
        parser.error(str(exc))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
