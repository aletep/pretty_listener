from __future__ import annotations

"""Resumable A/B benchmark for contextual long-media transcription.

The harness deliberately reuses frozen Community-1 timelines and the production
timed-window decoders.  It never runs diarization, mutates the source panel, or
implements its own chunk ownership policy.
"""

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
from importlib import metadata as importlib_metadata
import json
import math
import os
from pathlib import Path
import re
import statistics
import threading
import time
from typing import Any, Iterable, Mapping, Sequence

try:
    from .benchmark_ami import (
        DiarizationSegment,
        TimedWord,
        clip_segments,
        clip_words,
        concatenated_permutation_wer,
        diarization_error_rate,
        load_ami_words,
        load_rttm,
        normalize_tokens,
        word_error_rate,
    )
except ImportError:  # pragma: no cover - direct source-checkout execution
    from pretty_listener.benchmark_ami import (
        DiarizationSegment,
        TimedWord,
        clip_segments,
        clip_words,
        concatenated_permutation_wer,
        diarization_error_rate,
        load_ami_words,
        load_rttm,
        normalize_tokens,
        word_error_rate,
    )


SCHEMA_VERSION = 1
PLAN_FILENAME = "CONTEXT_AB_PLAN.json"
SUMMARY_FILENAME = "context_ab_summary.json"
REPORT_FILENAME = "CONTEXT_AB_REPORT.md"
COMMUNITY_BACKEND = "pyannote-community-1"
SPEAKER_ASSIGNMENT_POLICY_REVISION = "community-authoritative-injective-v1"
DEFAULT_COMMUNITY_REVISION = "3533c8cf8e369892e6b79ff1bf80f7b0286a54ee"
DEFAULT_REPEATS = 3
DEFAULT_BOUNDARY_BANDS = (0.25, 0.5, 1.0)
CONDITION_ON_PREVIOUS_TEXT_CHOICES = ("unchanged", "true", "false")


class ContextBenchmarkError(RuntimeError):
    """Raised when a frozen benchmark input or receipt is unsafe to use."""


def _normalize_decode_language(value: object) -> str | None:
    """Normalize the benchmark language profile; ``None`` means auto-detect."""

    if value is None:
        return None
    if not isinstance(value, str):
        raise ContextBenchmarkError("ASR decode language must be a string or null")
    normalized = value.strip()
    if not normalized or normalized.casefold() == "auto":
        return None
    return normalized


def _normalize_condition_on_previous_text(value: object) -> str:
    """Return the benchmark-only previous-text override policy."""

    normalized = "unchanged" if value is None else str(value).strip().lower()
    if normalized not in CONDITION_ON_PREVIOUS_TEXT_CHOICES:
        raise ContextBenchmarkError(
            "condition_on_previous_text must be true, false, or unchanged"
        )
    return normalized


class _BenchmarkDecodeProfileModel:
    """Apply benchmark-only decode overrides without touching production code."""

    def __init__(
        self,
        model: object,
        *,
        language: str | None,
        condition_on_previous_text: str,
    ) -> None:
        self._model = model
        self.language = _normalize_decode_language(language)
        self.condition_on_previous_text = _normalize_condition_on_previous_text(
            condition_on_previous_text
        )

    def transcribe(self, *args: object, **kwargs: object) -> object:
        profiled_kwargs = dict(kwargs)
        # Every current benchmark decoder supplies both options.  Override only
        # supplied kwargs so its compatibility retry can still remove an option
        # rejected by an older/mock model API.
        if "language" in profiled_kwargs:
            profiled_kwargs["language"] = self.language
        if (
            self.condition_on_previous_text != "unchanged"
            and "condition_on_previous_text" in profiled_kwargs
        ):
            profiled_kwargs["condition_on_previous_text"] = (
                self.condition_on_previous_text == "true"
            )
        transcribe = getattr(self._model, "transcribe")
        if not callable(transcribe):  # pragma: no cover - invalid model guard
            raise TypeError("Loaded ASR model has no callable transcribe method")
        return transcribe(*args, **profiled_kwargs)

    def __getattr__(self, name: str) -> object:
        return getattr(self._model, name)


@dataclass(frozen=True)
class ContextMode:
    id: str
    label: str
    strategy: str
    core_seconds: float | None = None
    context_seconds: float = 0.0
    deploy_candidate: bool = False

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


CONTEXT_MODES: tuple[ContextMode, ...] = (
    ContextMode(
        "exact_turns",
        "Current exact speaker turns",
        "turn_windows",
    ),
    ContextMode(
        "turn_padding_1_5",
        "Speaker turns with +/-1.5 s diagnostic context",
        "turn_windows",
        context_seconds=1.5,
    ),
    ContextMode(
        "chunks_29_0_5",
        "29 s core + 0.5 s context",
        "global_chunks",
        core_seconds=29.0,
        context_seconds=0.5,
        deploy_candidate=True,
    ),
    ContextMode(
        "chunks_28_1",
        "28 s core + 1 s context",
        "global_chunks",
        core_seconds=28.0,
        context_seconds=1.0,
        deploy_candidate=True,
    ),
    ContextMode(
        "chunks_27_5_1_25",
        "27.5 s core + 1.25 s context",
        "global_chunks",
        core_seconds=27.5,
        context_seconds=1.25,
        deploy_candidate=True,
    ),
    ContextMode(
        "whole_file",
        "Whole-file control",
        "whole_file",
    ),
)

MODE_BY_ID = {mode.id: mode for mode in CONTEXT_MODES}


@dataclass(frozen=True)
class AlignmentStep:
    operation: str
    reference_index: int | None
    hypothesis_index: int | None


@dataclass(frozen=True)
class ReferenceToken:
    text: str
    speaker: str
    started_at: float
    ended_at: float

    @property
    def midpoint(self) -> float:
        return (self.started_at + self.ended_at) / 2.0


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json_sha256(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _canonical_plan_payload(plan: Mapping[str, Any]) -> dict[str, object]:
    """Return the exact payload covered by ``plan_sha256``."""

    return {
        str(key): value
        for key, value in plan.items()
        if key not in {"created_at_utc", "plan_sha256"}
    }


def _validate_plan_integrity(
    plan: Mapping[str, Any], context: str = PLAN_FILENAME
) -> None:
    stored = plan.get("plan_sha256")
    if not isinstance(stored, str) or not stored:
        raise ContextBenchmarkError(f"{context} has no valid plan_sha256")
    observed = _json_sha256(_canonical_plan_payload(plan))
    if stored != observed:
        raise ContextBenchmarkError(
            f"{context} checksum mismatch; the saved plan was modified"
        )


def _distribution_version(name: str) -> str | None:
    try:
        return importlib_metadata.version(name)
    except importlib_metadata.PackageNotFoundError:
        return None


def _faster_whisper_repo_id(model: str) -> str | None:
    try:
        from faster_whisper.utils import _MODELS  # type: ignore[attr-defined]
    except (ImportError, AttributeError):
        return model if re.fullmatch(r"[^/]+/[^/]+", model) else None
    repo_id = _MODELS.get(model)
    if isinstance(repo_id, str):
        return repo_id
    return model if re.fullmatch(r"[^/]+/[^/]+", model) else None


def _huggingface_cache_root() -> Path:
    configured = os.environ.get("HF_HUB_CACHE") or os.environ.get(
        "HUGGINGFACE_HUB_CACHE"
    )
    if configured:
        return Path(configured).expanduser().resolve()
    try:
        from huggingface_hub.constants import HF_HUB_CACHE
    except ImportError:
        return (Path.home() / ".cache" / "huggingface" / "hub").resolve()
    return Path(HF_HUB_CACHE).expanduser().resolve()


def _model_artifact_manifest(path: Path) -> dict[str, object]:
    """Fingerprint a local model without re-reading content-addressed HF blobs."""

    if path.is_file():
        files = [path]
        root = path.parent
    elif path.is_dir():
        files = sorted(candidate for candidate in path.rglob("*") if candidate.is_file())
        root = path
    else:
        raise FileNotFoundError(path)
    identities: dict[str, dict[str, object]] = {}
    total_bytes = 0
    for file_path in files:
        relative = file_path.relative_to(root).as_posix()
        stat = file_path.stat()
        total_bytes += stat.st_size
        identity: str
        if file_path.is_symlink():
            resolved = file_path.resolve(strict=True)
            blob_id = resolved.name
            if resolved.parent.name == "blobs" and re.fullmatch(
                r"[0-9a-f]{40,64}", blob_id
            ):
                identity = f"huggingface-blob:{blob_id}"
            else:
                identity = f"sha256:{_sha256(resolved)}"
        else:
            identity = f"sha256:{_sha256(file_path)}"
        identities[relative] = {"bytes": stat.st_size, "identity": identity}
    return {
        "snapshot_manifest_sha256": _json_sha256({"files": identities}),
        "snapshot_file_count": len(files),
        "snapshot_bytes": total_bytes,
        "snapshot_hash_scope": (
            "relative file names, sizes, and cached content identities; "
            "not a byte-for-byte directory archive hash"
        ),
    }


def _resolved_model_artifact(
    requested_model: str, model_path: str | None
) -> dict[str, object]:
    explicit = Path(model_path).expanduser() if model_path else None
    if explicit is None:
        requested_path = Path(requested_model).expanduser()
        if requested_path.exists():
            explicit = requested_path
    if explicit is not None:
        resolved = explicit.resolve()
        result: dict[str, object] = {
            "resolution": "explicit_local_path",
            "resolved_path": str(resolved),
        }
        try:
            result.update(_model_artifact_manifest(resolved))
        except OSError as exc:
            result["artifact_fingerprint_error"] = type(exc).__name__
        snapshots_parent = resolved.parent
        if snapshots_parent.name == "snapshots":
            result["snapshot_revision"] = resolved.name
        return result

    repo_id = _faster_whisper_repo_id(requested_model)
    if repo_id is None:
        return {
            "resolution": "unresolved",
            "reason": "model is neither a local path nor a known repository alias",
        }
    cache_root = _huggingface_cache_root()
    repository_cache = cache_root / f"models--{repo_id.replace('/', '--')}"
    refs_main = repository_cache / "refs" / "main"
    revision: str | None = None
    resolution = "huggingface_cache_ref"
    if refs_main.is_file():
        revision = refs_main.read_text(encoding="utf-8").strip()
    else:
        snapshots = repository_cache / "snapshots"
        cached = sorted(path for path in snapshots.glob("*") if path.is_dir())
        if len(cached) == 1:
            revision = cached[0].name
            resolution = "single_huggingface_cached_snapshot"
    result = {
        "repository_id": repo_id,
        "cache_root": str(cache_root),
        "resolution": "unresolved",
    }
    if not revision:
        result["reason"] = "no unambiguous local snapshot was found"
        return result
    snapshots_root = (repository_cache / "snapshots").resolve()
    snapshot_path = (snapshots_root / revision).resolve()
    try:
        snapshot_path.relative_to(snapshots_root)
    except ValueError:
        result["reason"] = "cached revision escapes the snapshots directory"
        return result
    if not snapshot_path.is_dir():
        result["reason"] = "cached revision does not resolve to a local directory"
        return result
    result.update(
        {
            "resolution": resolution,
            "snapshot_revision": revision,
            "resolved_path": str(snapshot_path),
        }
    )
    try:
        result.update(_model_artifact_manifest(snapshot_path))
    except OSError as exc:
        result["artifact_fingerprint_error"] = type(exc).__name__
    return result


def _asr_runtime_provenance(
    *,
    requested_model: str,
    model_path: str | None,
    language: str | None = None,
    condition_on_previous_text: str = "unchanged",
) -> dict[str, object]:
    """Collect deterministic, offline-only ASR runtime provenance."""

    decode_language = _normalize_decode_language(language)
    previous_text = _normalize_condition_on_previous_text(
        condition_on_previous_text
    )
    return {
        "faster_whisper_version": _distribution_version("faster-whisper"),
        "ctranslate2_version": _distribution_version("ctranslate2"),
        "huggingface_hub_version": _distribution_version("huggingface-hub"),
        "requested_model": requested_model,
        "model_path_argument": model_path,
        "decode_profile": {
            "language": decode_language,
            "condition_on_previous_text": previous_text,
        },
        "network_used_for_resolution": False,
        "model_artifact": _resolved_model_artifact(requested_model, model_path),
    }


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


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


def _finite(value: object, context: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ContextBenchmarkError(f"{context} must be numeric")
    result = float(value)
    if not math.isfinite(result):
        raise ContextBenchmarkError(f"{context} must be finite")
    return result


def _mapping(value: object, context: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ContextBenchmarkError(f"{context} must be an object")
    return value


def _safe_source_path(root: Path, relative: object, context: str) -> Path:
    if not isinstance(relative, str) or not relative:
        raise ContextBenchmarkError(f"{context} must be a non-empty path")
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ContextBenchmarkError(f"{context} escapes the source root") from exc
    if not candidate.exists():
        raise ContextBenchmarkError(f"Missing {context}: {candidate}")
    return candidate


def _ensure_separate_roots(source_root: Path, output_root: Path) -> None:
    if source_root == output_root:
        raise ContextBenchmarkError("Output root must differ from the source panel")
    for left, right in ((source_root, output_root), (output_root, source_root)):
        try:
            right.relative_to(left)
        except ValueError:
            continue
        raise ContextBenchmarkError(
            "Source and output roots must not contain one another"
        )


def expand_reference_tokens(words: Sequence[TimedWord]) -> list[ReferenceToken]:
    expanded: list[ReferenceToken] = []
    for word in sorted(words, key=lambda item: (item.started_at, item.ended_at)):
        for token in normalize_tokens(word.text):
            expanded.append(
                ReferenceToken(
                    token,
                    word.speaker,
                    word.started_at,
                    word.ended_at,
                )
            )
    return expanded


def align_tokens(
    reference: Sequence[str],
    hypothesis: Sequence[str],
) -> list[AlignmentStep]:
    """Return deterministic Levenshtein operations with benchmark tie-breaking."""

    rows = len(reference) + 1
    columns = len(hypothesis) + 1
    costs = [[0] * columns for _ in range(rows)]
    parents: list[list[str | None]] = [[None] * columns for _ in range(rows)]
    for index in range(1, rows):
        costs[index][0] = index
        parents[index][0] = "deletion"
    for index in range(1, columns):
        costs[0][index] = index
        parents[0][index] = "insertion"
    for ref_index in range(1, rows):
        for hyp_index in range(1, columns):
            if reference[ref_index - 1] == hypothesis[hyp_index - 1]:
                costs[ref_index][hyp_index] = costs[ref_index - 1][hyp_index - 1]
                parents[ref_index][hyp_index] = "correct"
                continue
            candidates = (
                (costs[ref_index - 1][hyp_index - 1] + 1, "substitution"),
                (costs[ref_index - 1][hyp_index] + 1, "deletion"),
                (costs[ref_index][hyp_index - 1] + 1, "insertion"),
            )
            cost, operation = min(candidates, key=lambda item: item[0])
            costs[ref_index][hyp_index] = cost
            parents[ref_index][hyp_index] = operation

    steps: list[AlignmentStep] = []
    ref_index = len(reference)
    hyp_index = len(hypothesis)
    while ref_index or hyp_index:
        operation = parents[ref_index][hyp_index]
        if operation in {"correct", "substitution"}:
            ref_index -= 1
            hyp_index -= 1
            steps.append(AlignmentStep(operation, ref_index, hyp_index))
        elif operation == "deletion":
            ref_index -= 1
            steps.append(AlignmentStep(operation, ref_index, None))
        elif operation == "insertion":
            hyp_index -= 1
            steps.append(AlignmentStep(operation, None, hyp_index))
        else:  # pragma: no cover - defensive corruption guard
            raise RuntimeError("Invalid alignment backtrace")
    steps.reverse()
    return steps


def _active_speaker_count(
    segments: Sequence[DiarizationSegment],
    at: float,
) -> int:
    return len(
        {
            segment.speaker
            for segment in segments
            if segment.started_at <= at < segment.ended_at
        }
    )


def _nearest_reference_index(
    steps: Sequence[AlignmentStep],
    step_index: int,
) -> int | None:
    for distance in range(1, len(steps) + 1):
        before = step_index - distance
        if before >= 0 and steps[before].reference_index is not None:
            return steps[before].reference_index
        after = step_index + distance
        if after < len(steps) and steps[after].reference_index is not None:
            return steps[after].reference_index
    return None


def regional_error_counts(
    reference_tokens: Sequence[ReferenceToken],
    hypothesis_tokens: Sequence[str],
    reference_segments: Sequence[DiarizationSegment],
) -> dict[str, dict[str, object]]:
    """Split alignment errors by solo/overlap reference activity."""

    steps = align_tokens(
        [token.text for token in reference_tokens],
        hypothesis_tokens,
    )
    region_for_reference: list[str] = []
    for token in reference_tokens:
        active = _active_speaker_count(reference_segments, token.midpoint)
        region_for_reference.append(
            "overlap" if active > 1 else "solo" if active == 1 else "unknown"
        )
    counts = {
        name: {
            "substitutions": 0,
            "deletions": 0,
            "insertions": 0,
            "reference_words": region_for_reference.count(name),
            "hypothesis_words": 0,
        }
        for name in ("solo", "overlap", "unknown")
    }
    for step_index, step in enumerate(steps):
        ref_index = step.reference_index
        if ref_index is None:
            ref_index = _nearest_reference_index(steps, step_index)
        region = (
            region_for_reference[ref_index]
            if ref_index is not None and ref_index < len(region_for_reference)
            else "unknown"
        )
        if step.hypothesis_index is not None:
            counts[region]["hypothesis_words"] += 1
        if step.operation != "correct":
            counts[region][f"{step.operation}s"] += 1
    for value in counts.values():
        errors = sum(
            int(value[name])
            for name in ("substitutions", "deletions", "insertions")
        )
        denominator = int(value["reference_words"])
        value["errors"] = errors
        value["error_rate"] = (
            errors / denominator
            if denominator
            else 0.0 if errors == 0 else None
        )
        value["deletion_rate"] = (
            int(value["deletions"]) / denominator if denominator else None
        )
    return counts


def boundary_deletion_metrics(
    reference_tokens: Sequence[ReferenceToken],
    hypothesis_tokens: Sequence[str],
    boundaries: Sequence[float],
    *,
    bands: Sequence[float] = DEFAULT_BOUNDARY_BANDS,
) -> dict[str, dict[str, object]]:
    deletion_indexes = {
        step.reference_index
        for step in align_tokens(
            [token.text for token in reference_tokens], hypothesis_tokens
        )
        if step.operation == "deletion" and step.reference_index is not None
    }
    finite_boundaries = sorted(
        {float(value) for value in boundaries if math.isfinite(float(value))}
    )
    result: dict[str, dict[str, object]] = {}
    for band in bands:
        band = float(band)
        if band <= 0.0:
            raise ValueError("Boundary bands must be positive")
        indexes = {
            index
            for index, token in enumerate(reference_tokens)
            if finite_boundaries
            and min(abs(token.midpoint - value) for value in finite_boundaries) <= band
        }
        deletions = len(indexes & deletion_indexes)
        result[f"{band:g}"] = {
            "band_seconds": band,
            "reference_words": len(indexes),
            "deletions": deletions,
            "deletion_rate": deletions / len(indexes) if indexes else None,
        }
    return result


def _speaker_boundaries(
    segments: Sequence[DiarizationSegment],
    duration_seconds: float,
) -> list[float]:
    return sorted(
        {
            boundary
            for segment in segments
            for boundary in (segment.started_at, segment.ended_at)
            if 0.0 < boundary < duration_seconds
        }
    )


def count_boundary_duplicates(
    unit_texts: Sequence[str | Sequence[str]],
    *,
    maximum_ngram: int = 5,
) -> int:
    """Count repeated suffix/prefix tokens across adjacent decode units."""

    tokenized = [
        normalize_tokens(value)
        if isinstance(value, str)
        else [token for item in value for token in normalize_tokens(str(item))]
        for value in unit_texts
    ]
    duplicates = 0
    for left, right in zip(tokenized, tokenized[1:]):
        for width in range(min(maximum_ngram, len(left), len(right)), 0, -1):
            if left[-width:] == right[:width]:
                duplicates += width
                break
    return duplicates


def reference_aware_boundary_duplicates(
    reference_tokens: Sequence[str],
    unit_texts: Sequence[str | Sequence[str]],
    *,
    maximum_ngram: int = 5,
) -> dict[str, object]:
    """Count boundary repetitions only when one copy is a WER insertion.

    A raw suffix/prefix match cannot distinguish a decoder duplicate from a
    legitimate repeated phrase.  Aligning the flattened decode units against
    the manual reference lets the acceptance gate count only excess copies.
    Both sides of each matched token pair are considered because edit-distance
    tie breaking may align either copy to the reference.
    """

    units = [
        normalize_tokens(value)
        if isinstance(value, str)
        else [token for item in value for token in normalize_tokens(str(item))]
        for value in unit_texts
    ]
    flattened: list[str] = []
    offsets: list[int] = []
    for unit in units:
        offsets.append(len(flattened))
        flattened.extend(unit)

    duplicate_pairs: set[tuple[int, int]] = set()
    for boundary_index, (left, right) in enumerate(zip(units, units[1:])):
        maximum = min(maximum_ngram, len(left), len(right))
        width = next(
            (
                candidate
                for candidate in range(maximum, 0, -1)
                if left[-candidate:] == right[:candidate]
            ),
            0,
        )
        if not width:
            continue
        left_offset = offsets[boundary_index]
        right_offset = offsets[boundary_index + 1]
        for token_offset in range(width):
            duplicate_pairs.add(
                (
                    left_offset + len(left) - width + token_offset,
                    right_offset + token_offset,
                )
            )

    insertion_indexes = {
        step.hypothesis_index
        for step in align_tokens(reference_tokens, flattened)
        if step.operation == "insertion" and step.hypothesis_index is not None
    }
    insertion_duplicates = sum(
        left in insertion_indexes or right in insertion_indexes
        for left, right in duplicate_pairs
    )
    return {
        "count": insertion_duplicates,
        "raw_candidate_count": len(duplicate_pairs),
        "hypothesis_words": len(flattened),
        "rate": (
            insertion_duplicates / len(flattened) if flattened else 0.0
        ),
        "definition": (
            "tokens in the longest repeated 1..5-token suffix/prefix at each "
            "decode boundary for which either copy is a reference-aligned insertion"
        ),
    }


def _speaker_text_from_reference(
    words: Sequence[TimedWord],
) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {}
    for word in sorted(words, key=lambda item: (item.started_at, item.ended_at)):
        grouped.setdefault(word.speaker, []).append(word.text)
    return grouped


def _result_speaker(result: object) -> str:
    cluster_id = getattr(result, "local_cluster_id", None)
    return "unknown" if cluster_id is None else f"cluster:{int(cluster_id)}"


def score_hypothesis(
    *,
    reference_words: Sequence[TimedWord],
    reference_segments: Sequence[DiarizationSegment],
    hypothesis_results: Sequence[object],
    duration_seconds: float,
    exclusive_turns: Sequence[DiarizationSegment],
    decode_core_boundaries: Sequence[float],
    decode_unit_texts: Sequence[str | Sequence[str]],
    collar_seconds: float = 0.25,
    ignore_overlap_for_der: bool = True,
    boundary_bands: Sequence[float] = DEFAULT_BOUNDARY_BANDS,
) -> dict[str, object]:
    ordered_results = sorted(
        hypothesis_results,
        key=lambda item: (
            float(getattr(item, "started_at")),
            float(getattr(item, "ended_at")),
        ),
    )
    hypothesis_text = " ".join(
        str(getattr(item, "text", "")).strip()
        for item in ordered_results
        if str(getattr(item, "text", "")).strip()
    )
    reference_text = " ".join(word.text for word in reference_words)
    hypothesis_by_speaker: dict[str, list[str]] = {}
    ui_segments: list[DiarizationSegment] = []
    for item in ordered_results:
        text = str(getattr(item, "text", "")).strip()
        if not text:
            continue
        speaker = _result_speaker(item)
        hypothesis_by_speaker.setdefault(speaker, []).append(text)
        started_at = float(getattr(item, "started_at"))
        ended_at = max(started_at, float(getattr(item, "ended_at")))
        ui_segments.append(DiarizationSegment(speaker, started_at, ended_at))

    reference_tokens = expand_reference_tokens(reference_words)
    hypothesis_tokens = normalize_tokens(hypothesis_text)
    duplicates = reference_aware_boundary_duplicates(
        [token.text for token in reference_tokens],
        decode_unit_texts,
    )
    return {
        "wer": word_error_rate(reference_text, hypothesis_text).to_dict(),
        "wer_without_fillers": word_error_rate(
            reference_text,
            hypothesis_text,
            drop_fillers=True,
        ).to_dict(),
        "cpwer": concatenated_permutation_wer(
            _speaker_text_from_reference(reference_words),
            hypothesis_by_speaker,
        ).to_dict(),
        "ui_diarization": diarization_error_rate(
            reference_segments,
            ui_segments,
            collar=collar_seconds,
            ignore_overlap=ignore_overlap_for_der,
            evaluation_start=0.0,
            evaluation_end=duration_seconds,
        ).to_dict(),
        "duplicates": duplicates,
        "regional_errors": regional_error_counts(
            reference_tokens,
            hypothesis_tokens,
            reference_segments,
        ),
        "boundary_deletions": {
            "speaker_turns": boundary_deletion_metrics(
                reference_tokens,
                hypothesis_tokens,
                _speaker_boundaries(exclusive_turns, duration_seconds),
                bands=boundary_bands,
            ),
            "decode_cores": boundary_deletion_metrics(
                reference_tokens,
                hypothesis_tokens,
                decode_core_boundaries,
                bands=boundary_bands,
            ),
        },
    }


def _sum_edit(metrics: Sequence[Mapping[str, Any]]) -> dict[str, object]:
    result = {
        name: sum(int(metric[name]) for metric in metrics)
        for name in (
            "substitutions",
            "deletions",
            "insertions",
            "reference_words",
            "hypothesis_words",
        )
    }
    errors = sum(
        int(result[name]) for name in ("substitutions", "deletions", "insertions")
    )
    reference_words = int(result["reference_words"])
    result["errors"] = errors
    result["error_rate"] = (
        errors / reference_words
        if reference_words
        else 0.0 if errors == 0 else None
    )
    return result


def _sum_der(metrics: Sequence[Mapping[str, Any]]) -> dict[str, object]:
    fields = (
        "missed_speech",
        "false_alarm",
        "speaker_confusion",
        "reference_speaker_time",
        "scored_time",
    )
    result = {name: sum(float(metric[name]) for metric in metrics) for name in fields}
    error_time = sum(
        float(result[name])
        for name in ("missed_speech", "false_alarm", "speaker_confusion")
    )
    reference_time = float(result["reference_speaker_time"])
    result["error_time"] = error_time
    result["error_rate"] = (
        error_time / reference_time
        if reference_time
        else 0.0 if error_time == 0.0 else None
    )
    return result


def _sum_regional(metrics: Sequence[Mapping[str, Any]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for region in ("solo", "overlap", "unknown"):
        combined = _sum_edit(
            [_mapping(metric[region], f"regional_errors.{region}") for metric in metrics]
        )
        reference_words = int(combined["reference_words"])
        combined["deletion_rate"] = (
            int(combined["deletions"]) / reference_words
            if reference_words
            else None
        )
        result[region] = combined
    return result


def _sum_boundary_deletions(
    metrics: Sequence[Mapping[str, Any]],
) -> dict[str, object]:
    result: dict[str, object] = {}
    for boundary_kind in ("speaker_turns", "decode_cores"):
        values = [
            _mapping(metric[boundary_kind], f"boundary_deletions.{boundary_kind}")
            for metric in metrics
        ]
        bands: dict[str, object] = {}
        for band in ("0.25", "0.5", "1"):
            entries = [_mapping(value[band], f"{boundary_kind}.{band}") for value in values]
            reference_words = sum(int(entry["reference_words"]) for entry in entries)
            deletions = sum(int(entry["deletions"]) for entry in entries)
            bands[band] = {
                "band_seconds": float(entries[0]["band_seconds"]),
                "reference_words": reference_words,
                "deletions": deletions,
                "deletion_rate": (
                    deletions / reference_words if reference_words else None
                ),
            }
        result[boundary_kind] = bands
    return result


def _percentile(values: Sequence[float], probability: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * probability
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def aggregate_context_runs(
    runs: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, object]]:
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for run in runs:
        if run.get("status") != "ok":
            continue
        grouped.setdefault(str(run["mode_id"]), []).append(run)
    summary: dict[str, dict[str, object]] = {}
    for mode_id, rows in grouped.items():
        metrics = [_mapping(row["metrics"], "run.metrics") for row in rows]
        timings = [_mapping(row["timing"], "run.timing") for row in rows]
        elapsed = [float(timing["elapsed_seconds"]) for timing in timings]
        scoring = [float(timing.get("scoring_seconds", 0.0)) for timing in timings]
        duration = sum(float(row["duration_seconds"]) for row in rows)
        decoded_seconds = sum(float(timing["decoded_seconds"]) for timing in timings)
        duplicate_metrics = [
            _mapping(metric["duplicates"], "metrics.duplicates")
            for metric in metrics
        ]
        duplicates = sum(int(item["count"]) for item in duplicate_metrics)
        raw_duplicate_candidates = sum(
            int(item.get("raw_candidate_count", item["count"]))
            for item in duplicate_metrics
        )
        hypothesis_words = sum(
            int(item["hypothesis_words"]) for item in duplicate_metrics
        )
        per_clip: dict[str, list[float]] = {}
        for row, metric in zip(rows, metrics):
            rate = _mapping(metric["wer"], "metrics.wer").get("error_rate")
            if rate is not None:
                per_clip.setdefault(str(row["clip_id"]), []).append(float(rate))
        summary[mode_id] = {
            "mode": MODE_BY_ID[mode_id].to_dict(),
            "successful_runs": len(rows),
            "clip_count": len({str(row["clip_id"]) for row in rows}),
            "wer": _sum_edit(
                [_mapping(metric["wer"], "metrics.wer") for metric in metrics]
            ),
            "wer_without_fillers": _sum_edit(
                [
                    _mapping(metric["wer_without_fillers"], "metrics.wer_without_fillers")
                    for metric in metrics
                ]
            ),
            "cpwer": _sum_edit(
                [_mapping(metric["cpwer"], "metrics.cpwer") for metric in metrics]
            ),
            "ui_diarization": _sum_der(
                [
                    _mapping(metric["ui_diarization"], "metrics.ui_diarization")
                    for metric in metrics
                ]
            ),
            "regional_errors": _sum_regional(
                [
                    _mapping(metric["regional_errors"], "metrics.regional_errors")
                    for metric in metrics
                ]
            ),
            "boundary_deletions": _sum_boundary_deletions(
                [
                    _mapping(
                        metric["boundary_deletions"], "metrics.boundary_deletions"
                    )
                    for metric in metrics
                ]
            ),
            "duplicates": {
                "count": duplicates,
                "raw_candidate_count": raw_duplicate_candidates,
                "hypothesis_words": hypothesis_words,
                "rate": duplicates / hypothesis_words if hypothesis_words else 0.0,
            },
            "timing": {
                "elapsed_seconds": sum(elapsed),
                "mean_elapsed_seconds": statistics.fmean(elapsed),
                "p95_elapsed_seconds": _percentile(elapsed, 0.95),
                "scoring_seconds": sum(scoring),
                "mean_scoring_seconds": statistics.fmean(scoring),
                "audio_seconds": duration,
                "decoded_seconds": decoded_seconds,
                "rtf": sum(elapsed) / duration if duration else None,
                "decode_expansion": decoded_seconds / duration if duration else None,
                "peak_rss_mb": max(
                    (
                        float(timing["peak_rss_mb"])
                        for timing in timings
                        if timing.get("peak_rss_mb") is not None
                    ),
                    default=None,
                ),
                "peak_rss_delta_mb": max(
                    (
                        float(timing["peak_rss_delta_mb"])
                        for timing in timings
                        if timing.get("peak_rss_delta_mb") is not None
                    ),
                    default=None,
                ),
                "memory_measurement_note": (
                    "Absolute RSS includes the shared, already-loaded model; "
                    "delta is per-run but native allocator high-water may carry "
                    "across modes. RAM is descriptive and is not an acceptance gate."
                ),
            },
            "per_clip_wer": {
                clip_id: statistics.fmean(values)
                for clip_id, values in sorted(per_clip.items())
            },
        }
    return summary


def evaluate_acceptance(
    summary: Mapping[str, Mapping[str, Any]],
    *,
    baseline_mode: str = "exact_turns",
    minimum_wer_improvement: float = 0.01,
    minimum_deletion_reduction: float = 0.05,
    maximum_slowdown: float = 0.10,
    maximum_cpwer_regression: float = 0.005,
    maximum_ui_der_regression: float = 0.005,
    maximum_clip_wer_regression: float = 0.05,
) -> dict[str, object]:
    if baseline_mode not in summary:
        raise ContextBenchmarkError(f"Missing baseline mode: {baseline_mode}")
    baseline = summary[baseline_mode]
    baseline_wer = float(_mapping(baseline["wer"], "baseline.wer")["error_rate"])
    baseline_cpwer = float(
        _mapping(baseline["cpwer"], "baseline.cpwer")["error_rate"]
    )
    baseline_der = float(
        _mapping(baseline["ui_diarization"], "baseline.ui_diarization")[
            "error_rate"
        ]
    )
    baseline_deletions = int(
        _mapping(baseline["wer"], "baseline.wer")["deletions"]
    )
    baseline_rtf = float(_mapping(baseline["timing"], "baseline.timing")["rtf"])
    baseline_duplicates = int(
        _mapping(baseline["duplicates"], "baseline.duplicates")["count"]
    )
    baseline_per_clip = _mapping(baseline["per_clip_wer"], "baseline.per_clip_wer")
    decisions: dict[str, object] = {}
    for mode in CONTEXT_MODES:
        if not mode.deploy_candidate or mode.id not in summary:
            continue
        candidate = summary[mode.id]
        candidate_wer = float(
            _mapping(candidate["wer"], f"{mode.id}.wer")["error_rate"]
        )
        candidate_cpwer = float(
            _mapping(candidate["cpwer"], f"{mode.id}.cpwer")["error_rate"]
        )
        candidate_der = float(
            _mapping(candidate["ui_diarization"], f"{mode.id}.ui_diarization")[
                "error_rate"
            ]
        )
        candidate_deletions = int(
            _mapping(candidate["wer"], f"{mode.id}.wer")["deletions"]
        )
        candidate_rtf = float(
            _mapping(candidate["timing"], f"{mode.id}.timing")["rtf"]
        )
        candidate_duplicates = int(
            _mapping(candidate["duplicates"], f"{mode.id}.duplicates")["count"]
        )
        candidate_per_clip = _mapping(
            candidate["per_clip_wer"], f"{mode.id}.per_clip_wer"
        )
        clip_regressions = {
            clip_id: float(candidate_per_clip[clip_id]) - float(base_rate)
            for clip_id, base_rate in baseline_per_clip.items()
            if clip_id in candidate_per_clip
            and float(candidate_per_clip[clip_id]) - float(base_rate)
            > maximum_clip_wer_regression
        }
        deletion_reduction = (
            (baseline_deletions - candidate_deletions) / baseline_deletions
            if baseline_deletions
            else 0.0
        )
        slowdown = (
            candidate_rtf / baseline_rtf - 1.0
            if baseline_rtf > 0.0
            else math.inf
        )
        gates = {
            "wer_improves_by_one_point": (
                baseline_wer - candidate_wer >= minimum_wer_improvement
            ),
            "deletions_reduce_by_five_percent": (
                deletion_reduction >= minimum_deletion_reduction
            ),
            "slowdown_within_limit": slowdown <= maximum_slowdown,
            "cpwer_regression_within_half_point": (
                candidate_cpwer - baseline_cpwer <= maximum_cpwer_regression
            ),
            "ui_der_regression_within_half_point": (
                candidate_der - baseline_der <= maximum_ui_der_regression
            ),
            "duplicates_do_not_increase": (
                candidate_duplicates <= baseline_duplicates
            ),
            "no_clip_regression_over_five_points": not clip_regressions,
        }
        decisions[mode.id] = {
            "accepted": all(gates.values()),
            "gates": gates,
            "deltas": {
                "wer_points": candidate_wer - baseline_wer,
                "deletion_reduction": deletion_reduction,
                "slowdown": slowdown,
                "cpwer_points": candidate_cpwer - baseline_cpwer,
                "ui_der_points": candidate_der - baseline_der,
                "duplicate_count": candidate_duplicates - baseline_duplicates,
            },
            "clip_regressions": clip_regressions,
        }
    accepted = [
        mode_id
        for mode_id, raw in decisions.items()
        if bool(_mapping(raw, mode_id)["accepted"])
    ]
    selected: str | None = None
    if accepted:
        best_wer = min(
            float(_mapping(summary[mode_id]["wer"], f"{mode_id}.wer")["error_rate"])
            for mode_id in accepted
        )
        finalists = [
            mode_id
            for mode_id in accepted
            if float(
                _mapping(summary[mode_id]["wer"], f"{mode_id}.wer")["error_rate"]
            )
            <= best_wer + 0.0025
        ]
        selected = min(
            finalists,
            key=lambda mode_id: (
                float(_mapping(summary[mode_id]["timing"], "timing")["rtf"]),
                MODE_BY_ID[mode_id].context_seconds,
                -(MODE_BY_ID[mode_id].core_seconds or 0.0),
            ),
        )
    return {
        "baseline_mode": baseline_mode,
        "thresholds": {
            "minimum_wer_improvement": minimum_wer_improvement,
            "minimum_deletion_reduction": minimum_deletion_reduction,
            "maximum_slowdown": maximum_slowdown,
            "maximum_cpwer_regression": maximum_cpwer_regression,
            "maximum_ui_der_regression": maximum_ui_der_regression,
            "maximum_clip_wer_regression": maximum_clip_wer_regression,
            "near_tie_wer": 0.0025,
        },
        "candidates": decisions,
        "selected_mode": selected,
    }


class _PeakRssSampler:
    """Best-effort Linux RSS sampler; native ASR allocations are included."""

    def __init__(self, interval_seconds: float = 0.05) -> None:
        self.interval_seconds = interval_seconds
        self.start_mb: float | None = None
        self.peak_mb: float | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @staticmethod
    def _rss_mb() -> float | None:
        try:
            for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
                if line.startswith("VmRSS:"):
                    return float(line.split()[1]) / 1024.0
        except (OSError, ValueError, IndexError):
            return None
        return None

    def __enter__(self) -> "_PeakRssSampler":
        self.start_mb = self._rss_mb()
        self.peak_mb = self.start_mb

        def sample() -> None:
            while not self._stop.wait(self.interval_seconds):
                value = self._rss_mb()
                if value is not None:
                    self.peak_mb = max(self.peak_mb or value, value)

        self._thread = threading.Thread(target=sample, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        value = self._rss_mb()
        if value is not None:
            self.peak_mb = max(self.peak_mb or value, value)


@dataclass(frozen=True)
class _ClipContext:
    clip_id: str
    meeting_id: str
    wav_path: Path
    duration_seconds: float
    reference_words: tuple[TimedWord, ...]
    reference_segments: tuple[DiarizationSegment, ...]
    regular_segments: tuple[DiarizationSegment, ...]
    exclusive_segments: tuple[DiarizationSegment, ...]
    turns: tuple[object, ...]
    provenance: dict[str, object]


def _parse_cluster_id(label: object) -> int:
    match = re.fullmatch(r"cluster:(\d+)", str(label))
    if match is None:
        raise ContextBenchmarkError(f"Invalid Community cluster label: {label!r}")
    return int(match.group(1))


def _segments(value: object, context: str) -> tuple[DiarizationSegment, ...]:
    if not isinstance(value, list):
        raise ContextBenchmarkError(f"{context} must be a list")
    result: list[DiarizationSegment] = []
    for index, raw in enumerate(value):
        item = _mapping(raw, f"{context}[{index}]")
        started_at = _finite(item.get("started_at"), f"{context}[{index}].started_at")
        ended_at = _finite(item.get("ended_at"), f"{context}[{index}].ended_at")
        speaker = str(item.get("speaker"))
        _parse_cluster_id(speaker)
        if started_at < 0.0 or ended_at <= started_at:
            raise ContextBenchmarkError(f"{context}[{index}] has invalid bounds")
        result.append(DiarizationSegment(speaker, started_at, ended_at))
    return tuple(sorted(result, key=lambda item: (item.started_at, item.ended_at)))


def _load_clip_context(
    panel_root: Path,
    timeline_root: Path,
    clip: Mapping[str, Any],
    *,
    expected_revision: str,
) -> _ClipContext:
    try:
        from .config import SAMPLE_RATE
        from .models import SpeakerTurn
        from .speaker_turns import split_long_turns
    except ImportError:  # pragma: no cover
        from pretty_listener.config import SAMPLE_RATE
        from pretty_listener.models import SpeakerTurn
        from pretty_listener.speaker_turns import split_long_turns

    wav_path = _safe_source_path(panel_root, clip.get("audio_file"), "audio_file")
    clip_id = wav_path.stem
    meeting_id = str(clip.get("meeting_id") or "").strip()
    if not meeting_id:
        raise ContextBenchmarkError(f"Clip {clip_id} has no meeting_id")
    words_dir = _safe_source_path(
        panel_root, clip.get("words_directory"), "words_directory"
    )
    rttm_path = _safe_source_path(panel_root, clip.get("rttm_file"), "rttm_file")
    timeline_path = timeline_root / "results" / "community" / f"{clip_id}.json"
    if not timeline_path.is_file():
        raise ContextBenchmarkError(f"Missing frozen Community result: {timeline_path}")
    timeline = _mapping(_load_json(timeline_path), f"timeline {clip_id}")
    pipeline = _mapping(timeline.get("pipeline"), f"timeline {clip_id}.pipeline")
    inputs = _mapping(timeline.get("inputs"), f"timeline {clip_id}.inputs")
    duration = _finite(
        pipeline.get("duration_seconds"), f"timeline {clip_id}.duration_seconds"
    )
    wav_sha = _sha256(wav_path)
    if inputs.get("wav_sha256") != wav_sha:
        raise ContextBenchmarkError(f"Frozen timeline audio checksum mismatch: {clip_id}")
    if pipeline.get("diarization_backend") != COMMUNITY_BACKEND:
        raise ContextBenchmarkError(f"Frozen timeline is not Community-1: {clip_id}")
    if pipeline.get("diarization_model_revision") != expected_revision:
        raise ContextBenchmarkError(
            f"Community revision mismatch for {clip_id}: "
            f"{pipeline.get('diarization_model_revision')!r}"
        )
    if (
        pipeline.get("speaker_assignment_policy_revision")
        != SPEAKER_ASSIGNMENT_POLICY_REVISION
    ):
        raise ContextBenchmarkError(f"Speaker policy mismatch for {clip_id}")
    if pipeline.get("authoritative_cluster_collapses"):
        raise ContextBenchmarkError(f"Frozen timeline collapses clusters: {clip_id}")
    if pipeline.get("unassigned_attributed_local_clusters"):
        raise ContextBenchmarkError(f"Frozen timeline has unassigned clusters: {clip_id}")
    if pipeline.get("cluster_assignment_conflicts"):
        raise ContextBenchmarkError(f"Frozen timeline has cluster conflicts: {clip_id}")

    regular = _segments(
        pipeline.get("diarization_segments"), "pipeline.diarization_segments"
    )
    exclusive = _segments(
        pipeline.get("exclusive_diarization_segments"),
        "pipeline.exclusive_diarization_segments",
    )
    raw_turns = [
        SpeakerTurn(
            source="remote",
            started_at=segment.started_at,
            ended_at=segment.ended_at,
            sample_rate=SAMPLE_RATE,
            pcm_bytes=b"",
            local_cluster_id=_parse_cluster_id(segment.speaker),
            speech_duration=segment.ended_at - segment.started_at,
            audio_path=str(wav_path),
            audio_start_seconds=segment.started_at,
            audio_end_seconds=segment.ended_at,
            diarization_backend=COMMUNITY_BACKEND,
            diarization_model_revision=expected_revision,
        )
        for segment in exclusive
    ]
    turns = tuple(split_long_turns(raw_turns))
    expected_turn_count = int(pipeline.get("transcription_turn_count", -1))
    if len(turns) != expected_turn_count:
        raise ContextBenchmarkError(
            f"Frozen exclusive timeline cannot reproduce transcription turns for "
            f"{clip_id}: expected {expected_turn_count}, got {len(turns)}"
        )

    benchmark_arguments = _mapping(
        clip.get("benchmark_arguments", {}), f"clip {clip_id}.benchmark_arguments"
    )
    reference_offset = float(benchmark_arguments.get("reference_offset", 0.0))
    words = tuple(
        clip_words(
            load_ami_words(words_dir, meeting_id),
            clip_start=reference_offset,
            clip_duration=duration,
        )
    )
    rttm_id = str(benchmark_arguments.get("rttm_recording_id", meeting_id))
    rttm_offset = float(benchmark_arguments.get("rttm_offset", 0.0))
    reference_segments = tuple(
        clip_segments(
            load_rttm(rttm_path, rttm_id),
            clip_start=rttm_offset,
            clip_duration=duration,
        )
    )
    if not words or not reference_segments or not turns:
        raise ContextBenchmarkError(f"Clip {clip_id} has incomplete scoring inputs")
    return _ClipContext(
        clip_id=clip_id,
        meeting_id=meeting_id,
        wav_path=wav_path,
        duration_seconds=duration,
        reference_words=words,
        reference_segments=reference_segments,
        regular_segments=regular,
        exclusive_segments=exclusive,
        turns=turns,
        provenance={
            "wav": str(wav_path),
            "wav_sha256": wav_sha,
            "word_files": {
                str(path): _sha256(path)
                for path in sorted(words_dir.glob(f"{meeting_id}.*.words.xml"))
            },
            "rttm": str(rttm_path),
            "rttm_sha256": _sha256(rttm_path),
            "community_result": str(timeline_path),
            "community_result_sha256": _sha256(timeline_path),
            "community_revision": expected_revision,
            "speaker_assignment_policy_revision": (
                SPEAKER_ASSIGNMENT_POLICY_REVISION
            ),
        },
    )


def _turn_windows(context: _ClipContext, padding: float) -> tuple[object, ...]:
    try:
        from .transcription import TimedMediaDecodeWindow
    except ImportError:  # pragma: no cover
        from pretty_listener.transcription import TimedMediaDecodeWindow

    return tuple(
        TimedMediaDecodeWindow(
            core_start=float(getattr(turn, "audio_start_seconds")),
            core_end=float(getattr(turn, "audio_end_seconds")),
            decode_start=max(
                0.0, float(getattr(turn, "audio_start_seconds")) - padding
            ),
            decode_end=min(
                context.duration_seconds,
                float(getattr(turn, "audio_end_seconds")) + padding,
            ),
        )
        for turn in context.turns
    )


def _window_unit_texts(transcript: object, windows: Sequence[object]) -> list[str]:
    result: list[str] = []
    words = tuple(getattr(transcript, "words"))
    for index, window in enumerate(windows):
        core_start = float(getattr(window, "core_start"))
        core_end = float(getattr(window, "core_end"))
        is_last = index == len(windows) - 1
        result.append(
            "".join(
                str(getattr(word, "text"))
                for word in words
                if (midpoint := (
                    float(getattr(word, "started_at"))
                    + float(getattr(word, "ended_at"))
                ) / 2.0)
                >= core_start
                and (midpoint < core_end or (is_last and midpoint <= core_end))
            )
        )
    return result


def _run_mode(
    context: _ClipContext,
    mode: ContextMode,
    model: object,
    *,
    collar_seconds: float,
    score_overlap: bool,
) -> dict[str, object]:
    try:
        from .transcription import (
            _transcribe_turn,
            attribute_timed_media,
            build_chunked_timed_media_windows,
            decode_chunked_timed_media,
            decode_timed_media,
            decode_timed_windows,
        )
    except ImportError:  # pragma: no cover
        from pretty_listener.transcription import (
            _transcribe_turn,
            attribute_timed_media,
            build_chunked_timed_media_windows,
            decode_chunked_timed_media,
            decode_timed_media,
            decode_timed_windows,
        )

    started = time.monotonic()
    with _PeakRssSampler() as rss:
        if mode.id == "exact_turns":
            results = [_transcribe_turn(turn, model) for turn in context.turns]
            windows = _turn_windows(context, 0.0)
            unit_texts = [str(getattr(result, "text")) for result in results]
        elif mode.strategy == "turn_windows":
            windows = _turn_windows(context, mode.context_seconds)
            transcript = decode_timed_windows(
                str(context.wav_path),
                model,
                duration_seconds=context.duration_seconds,
                windows=windows,
            )
            results = attribute_timed_media(context.turns, transcript)
            unit_texts = _window_unit_texts(transcript, windows)
        elif mode.strategy == "global_chunks":
            if mode.core_seconds is None:
                raise RuntimeError(f"Mode {mode.id} has no core duration")
            windows = build_chunked_timed_media_windows(
                context.duration_seconds,
                core_seconds=mode.core_seconds,
                context_seconds=mode.context_seconds,
            )
            transcript = decode_chunked_timed_media(
                str(context.wav_path),
                model,
                duration_seconds=context.duration_seconds,
                core_seconds=mode.core_seconds,
                context_seconds=mode.context_seconds,
            )
            results = attribute_timed_media(context.turns, transcript)
            unit_texts = _window_unit_texts(transcript, windows)
        elif mode.strategy == "whole_file":
            windows = ()
            transcript = decode_timed_media(
                str(context.wav_path),
                model,
                duration_seconds=context.duration_seconds,
            )
            results = attribute_timed_media(context.turns, transcript)
            unit_texts = ["".join(str(getattr(word, "text")) for word in transcript.words)]
        else:  # pragma: no cover
            raise RuntimeError(f"Unknown context benchmark strategy: {mode.strategy}")

    elapsed = time.monotonic() - started
    scoring_started = time.monotonic()
    metrics = score_hypothesis(
        reference_words=context.reference_words,
        reference_segments=context.reference_segments,
        hypothesis_results=results,
        duration_seconds=context.duration_seconds,
        exclusive_turns=context.exclusive_segments,
        decode_core_boundaries=[
            float(getattr(window, "core_end"))
            for window in windows[:-1]
        ],
        decode_unit_texts=unit_texts,
        collar_seconds=collar_seconds,
        ignore_overlap_for_der=not score_overlap,
    )
    scoring_seconds = time.monotonic() - scoring_started
    decoded_seconds = (
        context.duration_seconds
        if mode.strategy == "whole_file"
        else sum(
            float(getattr(window, "decode_end"))
            - float(getattr(window, "decode_start"))
            for window in windows
        )
    )
    return {
        "metrics": metrics,
        "timing": {
            "elapsed_seconds": elapsed,
            "decoded_seconds": decoded_seconds,
            "rtf": elapsed / context.duration_seconds,
            "peak_rss_mb": rss.peak_mb,
            "rss_start_mb": rss.start_mb,
            "peak_rss_delta_mb": (
                None
                if rss.peak_mb is None or rss.start_mb is None
                else max(0.0, rss.peak_mb - rss.start_mb)
            ),
            "scoring_seconds": scoring_seconds,
        },
        "hypothesis": {
            "utterance_count": len(results),
            "text_sha256": _json_sha256(
                [str(getattr(result, "text", "")) for result in results]
            ),
            "decode_window_count": len(windows),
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


def _source_inventory() -> dict[str, dict[str, str]]:
    root = Path(__file__).resolve().parent
    names = (
        "benchmark_context_ab.py",
        "benchmark_ami.py",
        "transcription.py",
        "speaker_turns.py",
        "models.py",
    )
    return {
        name: {"path": str(root / name), "sha256": _sha256(root / name)}
        for name in names
    }


def prepare_context_plan(args: argparse.Namespace) -> dict[str, object]:
    panel_root = Path(args.panel_root).expanduser().resolve()
    timeline_root = Path(args.community_results_root).expanduser().resolve()
    output_root = Path(args.output_root).expanduser().resolve()
    if not panel_root.is_dir() or not timeline_root.is_dir():
        raise ContextBenchmarkError("Panel and Community result roots must exist")
    _ensure_separate_roots(panel_root, output_root)
    _ensure_separate_roots(timeline_root, output_root)
    manifest_path = panel_root / "MANIFEST.json"
    manifest = _mapping(_load_json(manifest_path), "MANIFEST.json")
    clips = manifest.get("clips")
    if not isinstance(clips, list):
        raise ContextBenchmarkError("MANIFEST.json clips must be a list")
    if args.expected_count is not None and len(clips) != args.expected_count:
        raise ContextBenchmarkError(
            f"Expected {args.expected_count} clips, found {len(clips)}"
        )
    requested_ids = (
        [value.strip() for value in args.modes.split(",") if value.strip()]
        if args.modes
        else [mode.id for mode in CONTEXT_MODES]
    )
    if not requested_ids:
        raise ContextBenchmarkError("At least one benchmark mode is required")
    duplicate_ids = sorted(
        mode_id for mode_id in set(requested_ids) if requested_ids.count(mode_id) > 1
    )
    if duplicate_ids:
        raise ContextBenchmarkError(
            "Duplicate modes: " + ", ".join(duplicate_ids)
        )
    unknown = sorted(set(requested_ids) - set(MODE_BY_ID))
    if unknown:
        raise ContextBenchmarkError("Unknown modes: " + ", ".join(unknown))
    decode_language = _normalize_decode_language(getattr(args, "language", None))
    condition_on_previous_text = _normalize_condition_on_previous_text(
        getattr(args, "condition_on_previous_text", "unchanged")
    )
    inventory = _source_inventory()
    items: list[dict[str, object]] = []
    for raw_clip in clips:
        clip = _mapping(raw_clip, "manifest clip")
        audio_path = _safe_source_path(panel_root, clip.get("audio_file"), "audio_file")
        clip_id = audio_path.stem
        meeting_id = str(clip.get("meeting_id") or "").strip()
        words_dir = _safe_source_path(
            panel_root, clip.get("words_directory"), "words_directory"
        )
        rttm_path = _safe_source_path(
            panel_root, clip.get("rttm_file"), "rttm_file"
        )
        reference_inputs = {
            "word_files": {
                str(path): _sha256(path)
                for path in sorted(words_dir.glob(f"{meeting_id}.*.words.xml"))
            },
            "rttm": str(rttm_path),
            "rttm_sha256": _sha256(rttm_path),
        }
        if not reference_inputs["word_files"]:
            raise ContextBenchmarkError(f"No AMI word files for {clip_id}")
        timeline_path = timeline_root / "results" / "community" / f"{clip_id}.json"
        if not timeline_path.is_file():
            raise ContextBenchmarkError(f"Missing Community result: {timeline_path}")
        items.append(
            {
                "clip_id": clip_id,
                "clip": dict(clip),
                "wav_sha256": _sha256(audio_path),
                "community_result": str(timeline_path),
                "community_result_sha256": _sha256(timeline_path),
                "reference_inputs": reference_inputs,
                "reference_inputs_sha256": _json_sha256(reference_inputs),
            }
        )
    core: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "purpose": "long-media context A/B using frozen Community-1 timelines",
        "panel_root": str(panel_root),
        "panel_manifest_sha256": _sha256(manifest_path),
        "community_results_root": str(timeline_root),
        "output_root": str(output_root),
        "expected_community_revision": args.community_revision,
        "modes": [MODE_BY_ID[mode_id].to_dict() for mode_id in requested_ids],
        "repeats": args.repeats,
        "settings": {
            "model": args.model,
            "device": args.device,
            "compute_type": args.compute_type,
            "device_index": args.device_index,
            "model_path": args.model_path,
            "language": decode_language,
            "condition_on_previous_text": condition_on_previous_text,
            "workers": 1,
            "der_collar_seconds": args.collar,
            "der_ignore_overlap": not args.score_overlap,
        },
        "source_dataset": manifest.get("dataset"),
        "source_inventory": inventory,
        "source_inventory_sha256": _json_sha256(inventory),
        "asr_runtime_provenance": _asr_runtime_provenance(
            requested_model=str(args.model),
            model_path=None if args.model_path is None else str(args.model_path),
            language=decode_language,
            condition_on_previous_text=condition_on_previous_text,
        ),
        "items": items,
    }
    plan = {**core, "plan_sha256": _json_sha256(core), "created_at_utc": _utc_now()}
    plan_path = output_root / PLAN_FILENAME
    if plan_path.exists():
        existing = _mapping(_load_json(plan_path), PLAN_FILENAME)
        _validate_plan_integrity(existing)
        if existing.get("plan_sha256") != plan["plan_sha256"]:
            raise ContextBenchmarkError(
                f"Existing plan differs: {plan_path}; use a new output root"
            )
        return dict(existing)
    output_root.mkdir(parents=True, exist_ok=True)
    _write_json_atomic(plan_path, plan)
    return plan


def _receipt_path(output_root: Path, clip_id: str, mode_id: str, repeat: int) -> Path:
    return output_root / "results" / clip_id / mode_id / f"repeat-{repeat}.json"


def _receipt_matches(path: Path, invocation_sha: str, *, retry_errors: bool) -> bool:
    if not path.is_file():
        return False
    receipt = _mapping(_load_json(path), f"receipt {path}")
    if receipt.get("schema_version") != SCHEMA_VERSION:
        raise ContextBenchmarkError(f"Invalid receipt schema: {path}")
    if receipt.get("invocation_sha256") != invocation_sha:
        raise ContextBenchmarkError(f"Receipt invocation mismatch: {path}")
    return not (retry_errors and receipt.get("status") != "ok")


def _set_decode_seed(seed: int) -> dict[str, object]:
    """Pair stochastic fallback decisions across modes for each repeat."""

    try:
        import ctranslate2
    except ImportError:
        return {"value": seed, "applied": False, "reason": "ctranslate2 unavailable"}
    setter = getattr(ctranslate2, "set_random_seed", None)
    if not callable(setter):
        return {
            "value": seed,
            "applied": False,
            "reason": "ctranslate2.set_random_seed unavailable",
            "ctranslate2_version": getattr(ctranslate2, "__version__", None),
        }
    setter(seed)
    return {
        "value": seed,
        "applied": True,
        "ctranslate2_version": getattr(ctranslate2, "__version__", None),
    }


def run_context_plan(args: argparse.Namespace, plan: Mapping[str, Any]) -> list[dict[str, object]]:
    try:
        from .transcription import _load_model
    except ImportError:  # pragma: no cover
        from pretty_listener.transcription import _load_model

    _validate_plan_integrity(plan, "in-memory context plan")
    settings = _mapping(plan["settings"], "plan.settings")
    planned_runtime = _mapping(
        plan.get("asr_runtime_provenance"), "plan.asr_runtime_provenance"
    )
    observed_runtime = _asr_runtime_provenance(
        requested_model=str(settings["model"]),
        model_path=(
            None if settings.get("model_path") is None else str(settings["model_path"])
        ),
        language=_normalize_decode_language(settings.get("language")),
        condition_on_previous_text=_normalize_condition_on_previous_text(
            settings.get("condition_on_previous_text", "unchanged")
        ),
    )
    if _json_sha256(planned_runtime) != _json_sha256(observed_runtime):
        raise ContextBenchmarkError(
            "ASR runtime provenance changed after the context plan was prepared"
        )

    panel_root = Path(str(plan["panel_root"])).resolve()
    timeline_root = Path(str(plan["community_results_root"])).resolve()
    output_root = Path(str(plan["output_root"])).resolve()
    mode_ids = [str(_mapping(value, "plan mode")["id"]) for value in plan["modes"]]
    pending: list[tuple[Mapping[str, Any], str, int, str, Path]] = []
    for raw_item in plan["items"]:
        item = _mapping(raw_item, "plan item")
        clip_id = str(item["clip_id"])
        for repeat in range(1, int(plan["repeats"]) + 1):
            for mode_id in mode_ids:
                invocation = {
                    "plan_sha256": plan["plan_sha256"],
                    "clip_id": clip_id,
                    "mode_id": mode_id,
                    "repeat": repeat,
                    "wav_sha256": item["wav_sha256"],
                    "community_result_sha256": item["community_result_sha256"],
                    "reference_inputs_sha256": item["reference_inputs_sha256"],
                }
                invocation_sha = _json_sha256(invocation)
                path = _receipt_path(output_root, clip_id, mode_id, repeat)
                if not _receipt_matches(
                    path, invocation_sha, retry_errors=args.retry_errors
                ):
                    pending.append((item, mode_id, repeat, invocation_sha, path))
    if args.max_runs is not None:
        pending = pending[: args.max_runs]
    if pending:
        model_artifact = _mapping(
            planned_runtime.get("model_artifact"),
            "plan.asr_runtime_provenance.model_artifact",
        )
        pinned_model_path = model_artifact.get("resolved_path")
        configured_model_path = settings.get("model_path")
        loaded_model = _load_model(
            str(settings["model"]),
            str(settings["device"]),
            str(settings["compute_type"]),
            int(settings["device_index"]),
            model_path=(
                str(configured_model_path)
                if configured_model_path is not None
                else (str(pinned_model_path) if pinned_model_path is not None else None)
            ),
        )
        model = _BenchmarkDecodeProfileModel(
            loaded_model,
            language=_normalize_decode_language(settings.get("language")),
            condition_on_previous_text=_normalize_condition_on_previous_text(
                settings.get("condition_on_previous_text", "unchanged")
            ),
        )
        cached_contexts: dict[str, _ClipContext] = {}
        for item, mode_id, repeat, invocation_sha, path in pending:
            clip_id = str(item["clip_id"])
            context = cached_contexts.get(clip_id)
            if context is None:
                context = _load_clip_context(
                    panel_root,
                    timeline_root,
                    _mapping(item["clip"], f"clip {clip_id}"),
                    expected_revision=str(plan["expected_community_revision"]),
                )
                cached_contexts[clip_id] = context
                if context.provenance.get("wav_sha256") != item.get("wav_sha256"):
                    raise ContextBenchmarkError(
                        f"Frozen audio input changed for {clip_id}"
                    )
                if context.provenance.get("community_result_sha256") != item.get(
                    "community_result_sha256"
                ):
                    raise ContextBenchmarkError(
                        f"Frozen Community timeline changed for {clip_id}"
                    )
                observed_reference_inputs = {
                    "word_files": context.provenance["word_files"],
                    "rttm": context.provenance["rttm"],
                    "rttm_sha256": context.provenance["rttm_sha256"],
                }
                if _json_sha256(observed_reference_inputs) != item.get(
                    "reference_inputs_sha256"
                ):
                    raise ContextBenchmarkError(
                        f"Frozen reference inputs changed for {clip_id}"
                    )
            core = {
                "schema_version": SCHEMA_VERSION,
                "invocation_sha256": invocation_sha,
                "plan_sha256": plan["plan_sha256"],
                "clip_id": clip_id,
                "meeting_id": context.meeting_id,
                "mode_id": mode_id,
                "mode": MODE_BY_ID[mode_id].to_dict(),
                "repeat": repeat,
                "duration_seconds": context.duration_seconds,
                "provenance": context.provenance,
            }
            seed = {"value": repeat - 1, "applied": False}
            try:
                seed = _set_decode_seed(repeat - 1)
                outcome = _run_mode(
                    context,
                    MODE_BY_ID[mode_id],
                    model,
                    collar_seconds=float(settings["der_collar_seconds"]),
                    score_overlap=not bool(settings["der_ignore_overlap"]),
                )
                receipt = {
                    **core,
                    "status": "ok",
                    "random_seed": seed,
                    **outcome,
                    "completed_at_utc": _utc_now(),
                }
            except Exception as exc:
                receipt = {
                    **core,
                    "status": "error",
                    "random_seed": seed,
                    "error": {"type": type(exc).__name__, "message": str(exc)},
                    "fallback_required": "exact_turns",
                    "partial_transcript_discarded": True,
                    "completed_at_utc": _utc_now(),
                }
            _write_json_atomic(path, receipt)

    receipts: list[dict[str, object]] = []
    for path in sorted((output_root / "results").glob("*/*/repeat-*.json")):
        receipts.append(dict(_mapping(_load_json(path), f"receipt {path}")))
    return receipts


def build_summary(
    plan: Mapping[str, Any], receipts: Sequence[Mapping[str, Any]]
) -> dict[str, object]:
    modes = [str(_mapping(value, "plan mode")["id"]) for value in plan["modes"]]
    expected_per_mode = len(plan["items"]) * int(plan["repeats"])
    expected = expected_per_mode * len(modes)
    mode_receipts = {
        mode_id: [
            receipt for receipt in receipts if str(receipt.get("mode_id")) == mode_id
        ]
        for mode_id in modes
    }
    relevant_receipts = [receipt for rows in mode_receipts.values() for receipt in rows]
    successful = [
        receipt for receipt in relevant_receipts if receipt.get("status") == "ok"
    ]
    failed = [
        receipt for receipt in relevant_receipts if receipt.get("status") != "ok"
    ]
    aggregate = aggregate_context_runs(successful)
    mode_status: dict[str, dict[str, object]] = {}
    for mode_id, rows in mode_receipts.items():
        mode_successful = sum(receipt.get("status") == "ok" for receipt in rows)
        mode_status[mode_id] = {
            "mode": MODE_BY_ID[mode_id].to_dict(),
            "expected_runs": expected_per_mode,
            "receipt_count": len(rows),
            "successful_runs": mode_successful,
            "failed_runs": len(rows) - mode_successful,
            "complete": (
                len(rows) == expected_per_mode
                and mode_successful == expected_per_mode
            ),
        }
    unexpected_receipts = [
        receipt for receipt in receipts if str(receipt.get("mode_id")) not in modes
    ]
    complete = (
        not unexpected_receipts
        and len(relevant_receipts) == expected
        and len(successful) == expected
    )
    acceptance: dict[str, object] | None = None
    complete_mode_ids = [
        mode_id for mode_id in modes if bool(mode_status[mode_id]["complete"])
    ]
    if "exact_turns" in complete_mode_ids and "exact_turns" in aggregate:
        acceptance_aggregate = {
            mode_id: aggregate[mode_id]
            for mode_id in complete_mode_ids
            if mode_id == "exact_turns" or MODE_BY_ID[mode_id].deploy_candidate
            if mode_id in aggregate
        }
        acceptance = evaluate_acceptance(acceptance_aggregate)
        acceptance["evaluated_complete_modes"] = list(acceptance_aggregate)
        acceptance["excluded_incomplete_candidate_modes"] = [
            mode_id
            for mode_id in modes
            if MODE_BY_ID[mode_id].deploy_candidate
            and mode_id not in complete_mode_ids
        ]

    def failed_detail(receipt: Mapping[str, Any]) -> dict[str, object]:
        error = receipt.get("error")
        error_mapping = error if isinstance(error, Mapping) else {}
        return {
            "clip_id": receipt.get("clip_id"),
            "mode_id": receipt.get("mode_id"),
            "repeat": receipt.get("repeat"),
            "error_type": error_mapping.get("type"),
            "error_message": error_mapping.get("message"),
        }

    return {
        "schema_version": SCHEMA_VERSION,
        "plan_sha256": plan["plan_sha256"],
        "created_at_utc": _utc_now(),
        "complete": complete,
        "expected_runs": expected,
        "receipt_count": len(receipts),
        "successful_runs": len(successful),
        "failed_runs": len(failed),
        "failed_run_details": [failed_detail(receipt) for receipt in failed],
        "unexpected_receipt_count": len(unexpected_receipts),
        "mode_status": mode_status,
        "asr_runtime_provenance": plan.get("asr_runtime_provenance"),
        "aggregate": aggregate,
        "acceptance": acceptance,
    }


def _rate(value: object) -> str:
    return "n/a" if value is None else f"{100.0 * float(value):.2f}%"


def _markdown_text(value: object) -> str:
    return str(value).replace("\n", " ").replace("|", "\\|")


def markdown_report(summary: Mapping[str, Any]) -> str:
    lines = [
        "# Context A/B benchmark",
        "",
        f"Complete: **{bool(summary['complete'])}**; "
        f"runs: **{summary['successful_runs']}/{summary['expected_runs']}**.",
        "",
        "## Run completeness by mode",
        "",
        "| Mode | Successful | Receipts | Expected | Complete |",
        "|---|---:|---:|---:|:---:|",
    ]
    mode_status = _mapping(summary.get("mode_status", {}), "summary.mode_status")
    for mode in CONTEXT_MODES:
        if mode.id not in mode_status:
            continue
        status = _mapping(mode_status[mode.id], f"mode_status.{mode.id}")
        lines.append(
            f"| {mode.label} | {status['successful_runs']} | "
            f"{status['receipt_count']} | {status['expected_runs']} | "
            f"{'yes' if status['complete'] else 'no'} |"
        )

    runtime = summary.get("asr_runtime_provenance")
    if isinstance(runtime, Mapping):
        artifact_value = runtime.get("model_artifact")
        artifact = artifact_value if isinstance(artifact_value, Mapping) else {}
        lines.extend(
            [
                "",
                "## ASR runtime provenance",
                "",
                f"- faster-whisper: `{_markdown_text(runtime.get('faster_whisper_version'))}`",
                f"- CTranslate2: `{_markdown_text(runtime.get('ctranslate2_version'))}`",
                f"- Hugging Face Hub: `{_markdown_text(runtime.get('huggingface_hub_version'))}`",
                f"- Requested model: `{_markdown_text(runtime.get('requested_model'))}`",
                f"- Repository: `{_markdown_text(artifact.get('repository_id', 'n/a'))}`",
                "- Snapshot revision: "
                f"`{_markdown_text(artifact.get('snapshot_revision', 'n/a'))}`",
                f"- Resolved path: `{_markdown_text(artifact.get('resolved_path', 'n/a'))}`",
                "- Snapshot manifest SHA-256: "
                f"`{_markdown_text(artifact.get('snapshot_manifest_sha256', 'n/a'))}`",
                "- Resolution used network: `false`",
            ]
        )

    failed_details_value = summary.get("failed_run_details", [])
    failed_details = (
        failed_details_value if isinstance(failed_details_value, Sequence) else []
    )
    lines.extend(["", "## Failed runs", ""])
    if failed_details:
        for raw_detail in failed_details:
            detail = _mapping(raw_detail, "failed run")
            lines.append(
                f"- `{_markdown_text(detail.get('clip_id'))}` / "
                f"`{_markdown_text(detail.get('mode_id'))}` / repeat "
                f"`{_markdown_text(detail.get('repeat'))}`: "
                f"`{_markdown_text(detail.get('error_type') or 'error')}` — "
                f"{_markdown_text(detail.get('error_message') or 'no message')}"
            )
    else:
        lines.append("None.")

    lines.extend(
        [
            "",
            "## Recognition metrics",
            "",
            "| Mode | WER | S / D / I | cpWER | UI DER | RTF | Decoded x | Duplicates |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    aggregate = _mapping(summary["aggregate"], "summary.aggregate")
    for mode in CONTEXT_MODES:
        if mode.id not in aggregate:
            continue
        item = _mapping(aggregate[mode.id], mode.id)
        wer = _mapping(item["wer"], "wer")
        timing = _mapping(item["timing"], "timing")
        duplicates = _mapping(item["duplicates"], "duplicates")
        lines.append(
            f"| {mode.label} | {_rate(wer['error_rate'])} | "
            f"{wer['substitutions']} / {wer['deletions']} / {wer['insertions']} | "
            f"{_rate(_mapping(item['cpwer'], 'cpwer')['error_rate'])} | "
            f"{_rate(_mapping(item['ui_diarization'], 'ui der')['error_rate'])} | "
            f"{float(timing['rtf']):.3f} | {float(timing['decode_expansion']):.3f} | "
            f"{duplicates['count']} |"
        )
    lines.extend(
        [
            "",
            "## Deletion diagnostics",
            "",
            "| Mode | Solo WER | Overlap WER | D near speaker +/-0.5 s | D near core +/-0.5 s |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    for mode in CONTEXT_MODES:
        if mode.id not in aggregate:
            continue
        item = _mapping(aggregate[mode.id], mode.id)
        regional = _mapping(item["regional_errors"], "regional_errors")
        boundaries = _mapping(item["boundary_deletions"], "boundary_deletions")
        speaker_band = _mapping(
            _mapping(boundaries["speaker_turns"], "speaker_turns")["0.5"],
            "speaker_turns.0.5",
        )
        core_band = _mapping(
            _mapping(boundaries["decode_cores"], "decode_cores")["0.5"],
            "decode_cores.0.5",
        )
        lines.append(
            f"| {mode.label} | "
            f"{_rate(_mapping(regional['solo'], 'solo')['error_rate'])} | "
            f"{_rate(_mapping(regional['overlap'], 'overlap')['error_rate'])} | "
            f"{_rate(speaker_band['deletion_rate'])} | "
            f"{_rate(core_band['deletion_rate'])} |"
        )
    acceptance = summary.get("acceptance")
    if isinstance(acceptance, Mapping):
        evaluated = acceptance.get("evaluated_complete_modes", [])
        excluded = acceptance.get("excluded_incomplete_candidate_modes", [])
        lines.extend(
            [
                "",
                "## Acceptance",
                "",
                f"Selected mode: **{acceptance.get('selected_mode') or 'none'}**.",
                "Acceptance is evaluated only from individually complete baseline "
                "and candidate modes; incomplete diagnostics do not suppress it.",
                f"Evaluated modes: `{_markdown_text(', '.join(map(str, evaluated)))}`.",
                f"Incomplete candidates excluded: "
                f"`{_markdown_text(', '.join(map(str, excluded)) or 'none')}`.",
            ]
        )
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Resumable context-window A/B on frozen Community-1 timelines."
    )
    parser.add_argument("--panel-root", required=True)
    parser.add_argument("--community-results-root", required=True)
    parser.add_argument("--output-root", required=True)
    parser.add_argument("--expected-count", type=int, default=15)
    parser.add_argument("--repeats", type=int, default=DEFAULT_REPEATS)
    parser.add_argument("--modes", help="Comma-separated mode ids; default: all")
    parser.add_argument("--model", default="turbo")
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--compute-type", default="int8")
    parser.add_argument("--device-index", type=int, default=0)
    parser.add_argument("--model-path")
    parser.add_argument(
        "--language",
        type=_normalize_decode_language,
        default=None,
        metavar="CODE|auto",
        help=(
            "Force an ASR language code, or use auto/null for detection "
            "(default: auto)"
        ),
    )
    parser.add_argument(
        "--condition-on-previous-text",
        choices=CONDITION_ON_PREVIOUS_TEXT_CHOICES,
        default="unchanged",
        help="Benchmark-only override for ASR previous-text conditioning",
    )
    parser.add_argument("--collar", type=float, default=0.25)
    parser.add_argument("--score-overlap", action="store_true")
    parser.add_argument("--community-revision", default=DEFAULT_COMMUNITY_REVISION)
    parser.add_argument("--retry-errors", action="store_true")
    parser.add_argument(
        "--max-runs",
        type=int,
        help="Stop after this many pending receipts (for an offline smoke run)",
    )
    parser.add_argument("--prepare-only", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.repeats <= 0:
        parser.error("--repeats must be positive")
    if args.max_runs is not None and args.max_runs <= 0:
        parser.error("--max-runs must be positive")
    try:
        plan = prepare_context_plan(args)
        if args.prepare_only:
            print(Path(str(plan["output_root"])) / PLAN_FILENAME)
            return 0
        receipts = run_context_plan(args, plan)
        summary = build_summary(plan, receipts)
        output_root = Path(str(plan["output_root"]))
        _write_json_atomic(output_root / SUMMARY_FILENAME, summary)
        _write_text_atomic(output_root / REPORT_FILENAME, markdown_report(summary))
        print(
            f"Context A/B: {summary['successful_runs']}/{summary['expected_runs']} "
            f"successful; complete={summary['complete']}"
        )
        print(output_root / REPORT_FILENAME)
        return 0 if summary["failed_runs"] == 0 else 2
    except (ContextBenchmarkError, FileNotFoundError, ValueError) as exc:
        parser.error(str(exc))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
