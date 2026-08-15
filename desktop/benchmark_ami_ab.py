from __future__ import annotations

"""Safe, resumable A/B harness for the frozen 15-clip AMI panel.

The legacy baseline is treated as an immutable input.  Community-1 results,
receipts, logs, and the paired report are written to a separate output tree.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import statistics
import subprocess
import sys
import time
from typing import Any, Mapping, Sequence
import unicodedata


SCHEMA_VERSION = 4
PLAN_FILENAME = "AB_PLAN.json"
DEFAULT_BASELINE = Path("/tmp/pretty-listener-ami-15")
DEFAULT_OUTPUT = Path("/tmp/pretty-listener-ami-15-community1")
DEFAULT_EXPECTED_COUNT = 15
COMMUNITY_REQUEST = "community"
COMMUNITY_BACKEND = "pyannote-community-1"
COMMUNITY_REVISION = "3533c8cf8e369892e6b79ff1bf80f7b0286a54ee"
SPEAKER_ASSIGNMENT_POLICY_REVISION = "community-authoritative-injective-v1"
BOOTSTRAP_SEED = 20_260_809
_WORD_RE = re.compile(r"[^\W_]+(?:'[^\W_]+)*", re.UNICODE)
_EDIT_KEYS = (
    "substitutions",
    "deletions",
    "insertions",
    "reference_words",
    "hypothesis_words",
    "errors",
)
_DER_KEYS = (
    "missed_speech",
    "false_alarm",
    "speaker_confusion",
    "reference_speaker_time",
    "scored_time",
    "error_time",
)
_TIMED_WORD_ARTIFACT_SCHEMA = 1
_RUNTIME_SOURCE_FILENAMES = (
    "benchmark_ami_ab.py",
    "benchmark_ami.py",
    "media_import.py",
    "storage.py",
    "speaker_turns.py",
    "transcription.py",
    "community_diarization.py",
    "community_worker.py",
    "models.py",
    "config.py",
    "diagnostics.py",
    "runtime.py",
    "voiceprint.py",
    "neural_voiceprint.py",
    "segmentation.py",
    "model_download.py",
)


class HarnessError(RuntimeError):
    pass


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _write_json_atomic(path: Path, value: Any) -> None:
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


def _append_event(path: Path, **event: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps(
                {"timestamp_utc": _utc_now(), **event},
                ensure_ascii=False,
                sort_keys=True,
            )
            + "\n"
        )
        handle.flush()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _json_sha256(value: Any) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _runtime_source_inventory(benchmark_script: Path) -> dict[str, dict[str, str]]:
    """Pin every in-tree module that can change paired pipeline semantics."""

    benchmark_script = benchmark_script.resolve()
    source_root = benchmark_script.parent
    paths: dict[str, Path] = {}
    for name in _RUNTIME_SOURCE_FILENAMES:
        if name == "benchmark_ami.py":
            path = benchmark_script
        elif name == "benchmark_ami_ab.py":
            path = Path(__file__).resolve()
        else:
            path = (source_root / name).resolve()
        paths[name] = path
    missing = [name for name, path in paths.items() if not path.is_file()]
    if missing:
        raise HarnessError(
            "Missing benchmark runtime source modules: " + ", ".join(missing)
        )
    return {
        name: {"path": str(path), "sha256": _sha256(path)}
        for name, path in paths.items()
    }


def _verify_runtime_source_inventory(
    value: Any,
    *,
    expected_sha256: Any,
) -> dict[str, dict[str, str]]:
    inventory = _require_mapping(value, "runtime_source_inventory")
    if expected_sha256 != _json_sha256(inventory):
        raise HarnessError("Runtime source inventory checksum is invalid")
    missing_keys = sorted(set(_RUNTIME_SOURCE_FILENAMES) - set(inventory))
    if missing_keys:
        raise HarnessError(
            "Runtime source inventory is incomplete: " + ", ".join(missing_keys)
        )
    verified: dict[str, dict[str, str]] = {}
    seen_paths: set[Path] = set()
    mismatches: list[str] = []
    for name, raw_entry in inventory.items():
        if not isinstance(name, str) or not name:
            raise HarnessError("Runtime source inventory contains an invalid key")
        entry = _require_mapping(raw_entry, f"runtime_source_inventory.{name}")
        path_value = entry.get("path")
        wanted = entry.get("sha256")
        if not isinstance(path_value, str) or not path_value:
            raise HarnessError(f"Runtime source path is invalid for {name}")
        if not isinstance(wanted, str) or not re.fullmatch(r"[0-9a-f]{64}", wanted):
            raise HarnessError(f"Runtime source checksum is invalid for {name}")
        path = Path(path_value).expanduser().resolve()
        if path in seen_paths:
            raise HarnessError(f"Runtime source path is duplicated: {path}")
        seen_paths.add(path)
        if not path.is_file():
            mismatches.append(f"{name}: missing ({path})")
        else:
            observed = _sha256(path)
            if observed != wanted:
                mismatches.append(f"{name}: expected {wanted}, got {observed}")
        verified[name] = {"path": str(path), "sha256": wanted}
    if mismatches:
        raise HarnessError(
            "Benchmark runtime source inventory changed: "
            + "; ".join(mismatches[:5])
        )
    return verified


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _validate_separate_roots(baseline: Path, output: Path) -> None:
    baseline = baseline.resolve()
    output = output.resolve()
    if baseline == output or _inside(output, baseline) or _inside(baseline, output):
        raise HarnessError(
            "Baseline and Community output directories must be disjoint (neither "
            "may contain the other)."
        )


def _safe_source_path(root: Path, relative: str) -> Path:
    candidate = (root / relative).resolve()
    if not _inside(candidate, root):
        raise HarnessError(f"Baseline checksum path escapes its root: {relative!r}")
    return candidate


def _checksum_manifest(root: Path) -> dict[str, str]:
    checksum_path = root / "SHA256SUMS"
    if not checksum_path.is_file():
        raise HarnessError(f"Missing frozen checksum manifest: {checksum_path}")
    checksums: dict[str, str] = {}
    for line_number, raw in enumerate(
        checksum_path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        if not raw.strip():
            continue
        parts = raw.split(maxsplit=1)
        if len(parts) != 2 or not re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            raise HarnessError(f"Invalid SHA256SUMS line {line_number}")
        relative = parts[1].lstrip("* ").strip()
        if not relative or relative in checksums:
            raise HarnessError(f"Invalid/duplicate SHA256SUMS path at line {line_number}")
        _safe_source_path(root, relative)
        checksums[relative] = parts[0].lower()
    if "MANIFEST.json" not in checksums:
        raise HarnessError("SHA256SUMS does not pin MANIFEST.json")
    return checksums


def _baseline_integrity(root: Path, item_ids: Sequence[str]) -> dict[str, str]:
    expected = _checksum_manifest(root)
    files = dict(expected)
    files["SHA256SUMS"] = _sha256(root / "SHA256SUMS")
    aggregate = root / "aggregate.json"
    if not aggregate.is_file():
        raise HarnessError(f"Missing baseline aggregate: {aggregate}")
    files["aggregate.json"] = _sha256(aggregate)
    for item_id in item_ids:
        relative = f"results/{item_id}.json"
        path = _safe_source_path(root, relative)
        if not path.is_file():
            raise HarnessError(f"Missing baseline result: {path}")
        files[relative] = _sha256(path)
    _verify_integrity(root, files)
    return dict(sorted(files.items()))


def _verify_integrity(root: Path, expected: Mapping[str, str]) -> None:
    mismatches: list[str] = []
    for relative, wanted in expected.items():
        path = _safe_source_path(root, relative)
        if not path.is_file():
            mismatches.append(f"{relative}: missing")
            continue
        observed = _sha256(path)
        if observed != wanted:
            mismatches.append(f"{relative}: expected {wanted}, got {observed}")
    if mismatches:
        preview = "; ".join(mismatches[:5])
        if len(mismatches) > 5:
            preview += f"; and {len(mismatches) - 5} more"
        raise HarnessError(f"Frozen baseline integrity check failed: {preview}")


def _require_mapping(value: Any, context: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise HarnessError(f"{context} must be an object")
    return value


def _finite(value: Any, context: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise HarnessError(f"{context} must be numeric")
    number = float(value)
    if not math.isfinite(number):
        raise HarnessError(f"{context} must be finite")
    return number


def _validate_edit(metric: Any, context: str) -> Mapping[str, Any]:
    metric = _require_mapping(metric, context)
    values = {key: _finite(metric.get(key), f"{context}.{key}") for key in _EDIT_KEYS}
    if min(values.values()) < 0:
        raise HarnessError(f"{context} contains a negative count")
    if not math.isclose(
        values["errors"],
        values["substitutions"] + values["deletions"] + values["insertions"],
        abs_tol=1e-9,
    ):
        raise HarnessError(f"{context}.errors has an invalid formula")
    denominator = values["reference_words"]
    expected = values["errors"] / denominator if denominator else 0.0
    if not math.isclose(
        _finite(metric.get("error_rate"), f"{context}.error_rate"),
        expected,
        rel_tol=1e-9,
        abs_tol=1e-9,
    ):
        raise HarnessError(f"{context}.error_rate has an invalid formula")
    return metric


def _validate_der(metric: Any, context: str) -> Mapping[str, Any]:
    metric = _require_mapping(metric, context)
    values = {key: _finite(metric.get(key), f"{context}.{key}") for key in _DER_KEYS}
    for key in (
        "missed_speech",
        "false_alarm",
        "speaker_confusion",
        "reference_speaker_time",
        "scored_time",
    ):
        if values[key] < 0:
            raise HarnessError(f"{context}.{key} is negative")
    component_sum = (
        values["missed_speech"]
        + values["false_alarm"]
        + values["speaker_confusion"]
    )
    if not math.isclose(values["error_time"], component_sum, abs_tol=1e-8):
        raise HarnessError(f"{context}.error_time has an invalid formula")
    denominator = values["reference_speaker_time"]
    expected = values["error_time"] / denominator if denominator else 0.0
    if not math.isclose(
        _finite(metric.get("error_rate"), f"{context}.error_rate"),
        expected,
        rel_tol=1e-8,
        abs_tol=1e-8,
    ):
        raise HarnessError(f"{context}.error_rate has an invalid formula")
    return metric


def _validate_baseline_result(result: Any, item_id: str) -> Mapping[str, Any]:
    result = _require_mapping(result, f"baseline result {item_id}")
    if result.get("schema_version") != 1:
        raise HarnessError(f"{item_id}: unsupported baseline result schema")
    settings = _require_mapping(result.get("settings"), f"{item_id}.settings")
    if int(settings.get("workers", 0)) != 1:
        raise HarnessError(f"{item_id}: baseline was not run with workers=1")
    if bool(settings.get("diarization_only")):
        raise HarnessError(f"{item_id}: baseline unexpectedly skipped transcription")
    requested = settings.get("diarization_backend_requested")
    actual = settings.get("diarization_backend_actual")
    if requested not in (None, "legacy") or actual not in (None, "legacy"):
        raise HarnessError(f"{item_id}: baseline is not the legacy backend")
    metrics = _require_mapping(result.get("metrics"), f"{item_id}.metrics")
    for key in ("wer", "wer_without_fillers", "cpwer"):
        _validate_edit(metrics.get(key), f"{item_id}.metrics.{key}")
    for key in ("diarization", "ui_diarization"):
        _validate_der(metrics.get(key), f"{item_id}.metrics.{key}")
    return result


def _timed_word_sequence_sha(words: Any, context: str) -> str:
    if not isinstance(words, list):
        raise HarnessError(f"{context} must be an array")
    canonical: list[list[object]] = []
    previous_start = -math.inf
    for index, raw_word in enumerate(words):
        word = _require_mapping(raw_word, f"{context}[{index}]")
        started_at = _finite(
            word.get("started_at"), f"{context}[{index}].started_at"
        )
        ended_at = _finite(
            word.get("ended_at"), f"{context}[{index}].ended_at"
        )
        text = word.get("text")
        if started_at < 0.0 or ended_at < started_at:
            raise HarnessError(f"{context}[{index}] has invalid bounds")
        if started_at < previous_start:
            raise HarnessError(f"{context} is not time ordered")
        if not isinstance(text, str) or not text.strip():
            raise HarnessError(f"{context}[{index}].text is empty")
        canonical.append([started_at, ended_at, text])
        previous_start = started_at
    return _json_sha256(canonical)


def _validate_timed_word_artifact(
    value: Any,
    baseline: Mapping[str, Any],
    item_id: str,
) -> Mapping[str, Any]:
    artifact = _require_mapping(value, f"{item_id}.timed_words")
    if artifact.get("schema_version") != _TIMED_WORD_ARTIFACT_SCHEMA:
        raise HarnessError(f"{item_id}: unsupported timed-word artifact schema")
    inputs = _require_mapping(baseline.get("inputs"), f"{item_id}.baseline.inputs")
    source = _require_mapping(artifact.get("source"), f"{item_id}.timed_words.source")
    if not _same_path(source.get("wav"), inputs.get("wav")):
        raise HarnessError(f"{item_id}: timed-word artifact audio differs")
    if source.get("wav_sha256") != inputs.get("wav_sha256"):
        raise HarnessError(f"{item_id}: timed-word artifact audio checksum differs")
    pipeline = _require_mapping(
        baseline.get("pipeline"), f"{item_id}.baseline.pipeline"
    )
    duration = _finite(source.get("duration_seconds"), f"{item_id}.source.duration")
    if not math.isclose(
        duration,
        _finite(pipeline.get("duration_seconds"), f"{item_id}.baseline.duration"),
        abs_tol=1e-9,
    ):
        raise HarnessError(f"{item_id}: timed-word artifact duration differs")
    expected_settings = _require_mapping(
        baseline.get("settings"), f"{item_id}.baseline.settings"
    )
    settings = _require_mapping(
        artifact.get("settings"), f"{item_id}.timed_words.settings"
    )
    for key in (
        "model",
        "device",
        "compute_type",
        "device_index",
        "model_path",
    ):
        if settings.get(key) != expected_settings.get(key):
            raise HarnessError(f"{item_id}: timed-word setting {key} differs")
    transcript = _require_mapping(
        artifact.get("transcript"), f"{item_id}.timed_words.transcript"
    )
    if transcript.get("schema_version") != 1:
        raise HarnessError(f"{item_id}: invalid transcript payload schema")
    if not _same_path(transcript.get("audio_path"), inputs.get("wav")):
        raise HarnessError(f"{item_id}: transcript payload audio differs")
    if not math.isclose(
        _finite(
            transcript.get("duration_seconds"),
            f"{item_id}.transcript.duration_seconds",
        ),
        duration,
        abs_tol=1e-9,
    ):
        raise HarnessError(f"{item_id}: transcript payload duration differs")
    sequence_sha = _timed_word_sequence_sha(
        transcript.get("words"), f"{item_id}.transcript.words"
    )
    if artifact.get("word_sequence_sha256") != sequence_sha:
        raise HarnessError(f"{item_id}: timed-word sequence checksum is invalid")
    return artifact


def _same_path(left: Any, right: Any) -> bool:
    if left in (None, "") or right in (None, ""):
        return left in (None, "") and right in (None, "")
    return Path(str(left)).expanduser().resolve() == Path(str(right)).expanduser().resolve()


def _compare_inputs_and_settings(
    baseline: Mapping[str, Any],
    community: Mapping[str, Any],
    item_id: str,
) -> None:
    if baseline.get("meeting_id") != community.get("meeting_id"):
        raise HarnessError(f"{item_id}: meeting_id differs from baseline")
    old_inputs = _require_mapping(baseline.get("inputs"), f"{item_id}.baseline.inputs")
    new_inputs = _require_mapping(community.get("inputs"), f"{item_id}.community.inputs")
    for key in ("wav", "rttm"):
        if not _same_path(old_inputs.get(key), new_inputs.get(key)):
            raise HarnessError(f"{item_id}: input {key} differs from baseline")
    for key in (
        "wav_sha256",
        "ami_word_files",
        "rttm_sha256",
        "rttm_recording_id",
        "rttm_offset_seconds",
        "reference_offset_seconds",
        "diarization_reference",
    ):
        if old_inputs.get(key) != new_inputs.get(key):
            raise HarnessError(f"{item_id}: input field {key} differs from baseline")
    old_settings = _require_mapping(
        baseline.get("settings"), f"{item_id}.baseline.settings"
    )
    new_settings = _require_mapping(
        community.get("settings"), f"{item_id}.community.settings"
    )
    for key in (
        "diarization_only",
        "model",
        "device",
        "compute_type",
        "device_index",
        "workers",
        "model_path",
        "der_collar_seconds",
        "der_ignore_overlap",
    ):
        if old_settings.get(key) != new_settings.get(key):
            raise HarnessError(f"{item_id}: setting {key} differs from baseline")
    old_reference = _require_mapping(
        baseline.get("reference"), f"{item_id}.baseline.reference"
    )
    new_reference = _require_mapping(
        community.get("reference"), f"{item_id}.community.reference"
    )
    for key in ("word_count", "timed_word_count", "speaker_count", "diarization_segment_count"):
        if old_reference.get(key) != new_reference.get(key):
            raise HarnessError(f"{item_id}: reference field {key} differs from baseline")
    old_pipeline = _require_mapping(
        baseline.get("pipeline"), f"{item_id}.baseline.pipeline"
    )
    new_pipeline = _require_mapping(
        community.get("pipeline"), f"{item_id}.community.pipeline"
    )
    if not math.isclose(
        _finite(old_pipeline.get("duration_seconds"), f"{item_id}.baseline.duration"),
        _finite(new_pipeline.get("duration_seconds"), f"{item_id}.community.duration"),
        abs_tol=1e-9,
    ):
        raise HarnessError(f"{item_id}: audio duration differs from baseline")


def _validate_paired_result(
    result: Any,
    baseline: Mapping[str, Any],
    item_id: str,
    *,
    requested_backend: str,
    actual_backend: str,
    model_revision: str | None,
    artifact_sha256: str,
    word_sequence_sha256: str,
) -> Mapping[str, Any]:
    result = _require_mapping(result, f"paired result {item_id}")
    if result.get("schema_version") != 1:
        raise HarnessError(f"{item_id}: unsupported paired result schema")
    settings = _require_mapping(result.get("settings"), f"{item_id}.settings")
    pipeline = _require_mapping(result.get("pipeline"), f"{item_id}.pipeline")
    if settings.get("diarization_backend_requested") != requested_backend:
        raise HarnessError(f"{item_id}: wrong diarization backend was requested")
    for context, observed in (
        ("settings", settings.get("diarization_backend_actual")),
        ("pipeline", pipeline.get("diarization_backend")),
    ):
        if observed != actual_backend:
            raise HarnessError(
                f"{item_id}: backend fallback is forbidden ({context} reported {observed!r})"
            )
    revisions = {
        settings.get("diarization_model_revision"),
        pipeline.get("diarization_model_revision"),
    }
    if revisions != {model_revision}:
        raise HarnessError(
            f"{item_id}: expected diarization revision {model_revision!r}, "
            f"got {sorted(str(value) for value in revisions)}"
        )
    if int(settings.get("workers", 0)) != 1:
        raise HarnessError(f"{item_id}: Community run did not use workers=1")
    for key in ("diarization_segments", "exclusive_diarization_segments"):
        if not isinstance(pipeline.get(key), list):
            raise HarnessError(f"{item_id}: pipeline.{key} is missing")
    if pipeline.get("timed_words_artifact_sha256") != artifact_sha256:
        raise HarnessError(f"{item_id}: paired result used another ASR artifact")
    if pipeline.get("timed_word_sequence_sha256") != word_sequence_sha256:
        raise HarnessError(f"{item_id}: paired result word sequence differs")
    if int(pipeline.get("timed_word_count", -1)) < 0:
        raise HarnessError(f"{item_id}: paired result timed-word count is invalid")
    metrics = _require_mapping(result.get("metrics"), f"{item_id}.metrics")
    for key in ("wer", "wer_without_fillers", "cpwer"):
        _validate_edit(metrics.get(key), f"{item_id}.metrics.{key}")
    for key in ("diarization", "exclusive_diarization", "ui_diarization"):
        _validate_der(metrics.get(key), f"{item_id}.metrics.{key}")
    if actual_backend == COMMUNITY_BACKEND:
        if (
            pipeline.get("speaker_assignment_policy_revision")
            != SPEAKER_ASSIGNMENT_POLICY_REVISION
        ):
            raise HarnessError(
                f"{item_id}: missing/outdated speaker assignment policy revision"
            )
        raw_mapping = pipeline.get("cluster_to_final_speaker")
        mapping = _require_mapping(
            raw_mapping, f"{item_id}.pipeline.cluster_to_final_speaker"
        )
        clean_mapping: dict[int, str] = {}
        for raw_cluster_id, raw_speaker in mapping.items():
            try:
                cluster_id = int(raw_cluster_id)
            except (TypeError, ValueError) as exc:
                raise HarnessError(
                    f"{item_id}: invalid local cluster mapping key"
                ) from exc
            if cluster_id <= 0 or str(cluster_id) != str(raw_cluster_id):
                raise HarnessError(f"{item_id}: invalid local cluster id {raw_cluster_id!r}")
            if not isinstance(raw_speaker, str) or not re.fullmatch(
                r"speaker:[1-9][0-9]*", raw_speaker
            ):
                raise HarnessError(
                    f"{item_id}: cluster {cluster_id} has no final speaker"
                )
            clean_mapping[cluster_id] = raw_speaker
        attributed_count = int(
            _finite(
                pipeline.get("attributed_local_cluster_count"),
                f"{item_id}.pipeline.attributed_local_cluster_count",
            )
        )
        detected_count = int(
            _finite(
                pipeline.get("detected_cluster_count"),
                f"{item_id}.pipeline.detected_cluster_count",
            )
        )
        regular_cluster_ids: set[int] = set()
        for index, raw_segment in enumerate(pipeline["diarization_segments"]):
            segment = _require_mapping(
                raw_segment, f"{item_id}.pipeline.diarization_segments[{index}]"
            )
            speaker = segment.get("speaker")
            match = (
                re.fullmatch(r"cluster:([1-9][0-9]*)", speaker)
                if isinstance(speaker, str)
                else None
            )
            if match is None:
                raise HarnessError(
                    f"{item_id}: regular Community timeline has an invalid cluster label"
                )
            regular_cluster_ids.add(int(match.group(1)))
        if detected_count != len(regular_cluster_ids):
            raise HarnessError(
                f"{item_id}: detected cluster count differs from the regular "
                "Community timeline"
            )
        if attributed_count != len(clean_mapping) or not (
            0 <= attributed_count <= detected_count
        ):
            raise HarnessError(f"{item_id}: inconsistent attributed cluster count")
        if len(set(clean_mapping.values())) != len(clean_mapping):
            raise HarnessError(
                f"{item_id}: Community local clusters collapse to one final speaker"
            )
        for key in (
            "authoritative_cluster_collapses",
            "unassigned_attributed_local_clusters",
            "cluster_assignment_conflicts",
        ):
            if pipeline.get(key) != []:
                raise HarnessError(f"{item_id}: pipeline.{key} must be empty")
        utterances = pipeline.get("utterances")
        if not isinstance(utterances, list):
            raise HarnessError(f"{item_id}: pipeline.utterances must be an array")
        final_labels = {
            str(_require_mapping(row, f"{item_id}.utterance").get("speaker"))
            for row in utterances
        }
        final_stream_count = int(
            _finite(
                pipeline.get("final_speaker_stream_count"),
                f"{item_id}.pipeline.final_speaker_stream_count",
            )
        )
        if final_stream_count != len(final_labels):
            raise HarnessError(f"{item_id}: inconsistent final speaker stream count")
        cpwer = _require_mapping(metrics.get("cpwer"), f"{item_id}.metrics.cpwer")
        cpwer_stream_count = int(
            _finite(
                cpwer.get("hypothesis_speakers"),
                f"{item_id}.metrics.cpwer.hypothesis_speakers",
            )
        )
        if cpwer_stream_count != final_stream_count:
            raise HarnessError(
                f"{item_id}: cpWER stream count differs from final speaker streams"
            )
    _compare_inputs_and_settings(baseline, result, item_id)
    return result


def _validate_legacy_result(
    result: Any,
    baseline: Mapping[str, Any],
    item_id: str,
    *,
    artifact_sha256: str,
    word_sequence_sha256: str,
) -> Mapping[str, Any]:
    return _validate_paired_result(
        result,
        baseline,
        item_id,
        requested_backend="legacy",
        actual_backend="legacy",
        model_revision="speaker-turn-analyzer-v1",
        artifact_sha256=artifact_sha256,
        word_sequence_sha256=word_sequence_sha256,
    )


def _validate_community_result(
    result: Any,
    baseline: Mapping[str, Any],
    item_id: str,
    *,
    artifact_sha256: str,
    word_sequence_sha256: str,
) -> Mapping[str, Any]:
    return _validate_paired_result(
        result,
        baseline,
        item_id,
        requested_backend=COMMUNITY_REQUEST,
        actual_backend=COMMUNITY_BACKEND,
        model_revision=COMMUNITY_REVISION,
        artifact_sha256=artifact_sha256,
        word_sequence_sha256=word_sequence_sha256,
    )


def _clip_id(clip: Mapping[str, Any]) -> str:
    audio = clip.get("audio_file")
    if not isinstance(audio, str) or not audio:
        raise HarnessError("Every manifest clip must have audio_file")
    item_id = Path(audio).stem
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", item_id):
        raise HarnessError(f"Unsafe clip id: {item_id!r}")
    return item_id


def _option(arguments: list[str], name: str, value: Any) -> None:
    if value is not None:
        arguments.extend([name, str(value)])


def _invocation_arguments(
    baseline_root: Path,
    clip: Mapping[str, Any],
    baseline: Mapping[str, Any],
) -> list[str]:
    inputs = _require_mapping(baseline.get("inputs"), "baseline.inputs")
    settings = _require_mapping(baseline.get("settings"), "baseline.settings")
    benchmark = clip.get("benchmark_arguments", {})
    benchmark = _require_mapping(benchmark, "clip.benchmark_arguments")
    words_directory = clip.get("words_directory")
    if not isinstance(words_directory, str) or not words_directory:
        raise HarnessError(f"{_clip_id(clip)}: words_directory is missing")
    words_path = _safe_source_path(baseline_root, words_directory)
    arguments: list[str] = [
        "--wav",
        str(Path(str(inputs["wav"])).resolve()),
        "--ami-words-dir",
        str(words_path),
        "--meeting-id",
        str(baseline["meeting_id"]),
        "--reference-offset",
        str(inputs.get("reference_offset_seconds", 0.0)),
    ]
    if inputs.get("rttm"):
        _option(arguments, "--rttm", Path(str(inputs["rttm"])).resolve())
    _option(arguments, "--rttm-recording-id", inputs.get("rttm_recording_id"))
    _option(arguments, "--rttm-offset", inputs.get("rttm_offset_seconds"))
    for key, option in (
        ("model", "--model"),
        ("device", "--device"),
        ("compute_type", "--compute-type"),
        ("device_index", "--device-index"),
        ("workers", "--workers"),
        ("model_path", "--model-path"),
        ("der_collar_seconds", "--collar"),
    ):
        _option(arguments, option, settings.get(key))
    if not bool(settings.get("der_ignore_overlap", True)):
        arguments.append("--score-overlap")
    if benchmark.get("meeting_id") not in (None, baseline.get("meeting_id")):
        raise HarnessError(f"{_clip_id(clip)}: manifest/result meeting mismatch")
    return arguments


def _load_panel(
    baseline_root: Path,
    expected_count: int,
) -> tuple[Mapping[str, Any], list[tuple[str, Mapping[str, Any], Mapping[str, Any]]]]:
    manifest_path = baseline_root / "MANIFEST.json"
    manifest = _require_mapping(_load_json(manifest_path), "MANIFEST.json")
    clips = manifest.get("clips")
    if not isinstance(clips, list) or len(clips) != expected_count:
        raise HarnessError(
            f"Expected {expected_count} frozen clips, found "
            f"{len(clips) if isinstance(clips, list) else 'no clips[]'}"
        )
    panel: list[tuple[str, Mapping[str, Any], Mapping[str, Any]]] = []
    seen: set[str] = set()
    for raw_clip in clips:
        clip = _require_mapping(raw_clip, "manifest clip")
        item_id = _clip_id(clip)
        if item_id in seen:
            raise HarnessError(f"Duplicate clip id: {item_id}")
        seen.add(item_id)
        result_path = baseline_root / "results" / f"{item_id}.json"
        baseline = _validate_baseline_result(_load_json(result_path), item_id)
        panel.append((item_id, clip, baseline))
    aggregate = _require_mapping(_load_json(baseline_root / "aggregate.json"), "aggregate")
    if (
        int(aggregate.get("completed_recordings", -1)) != expected_count
        or not bool(aggregate.get("complete"))
    ):
        raise HarnessError("Frozen baseline aggregate is incomplete")
    return manifest, panel


def _default_benchmark_script() -> Path:
    return Path(__file__).with_name("benchmark_ami.py").resolve()


def _default_python() -> Path:
    candidate = Path(__file__).parent / ".venv" / "bin" / "python"
    # Keep the venv symlink path: resolving it to /usr/bin/python would discard
    # pyvenv.cfg discovery and run the benchmark outside the desktop environment.
    return candidate.absolute() if candidate.is_file() else Path(sys.executable).absolute()


def prepare_plan(
    baseline_root: Path,
    output_root: Path,
    *,
    expected_count: int = DEFAULT_EXPECTED_COUNT,
    benchmark_script: Path | None = None,
    python: Path | None = None,
    refresh: bool = False,
) -> dict[str, Any]:
    baseline_root = baseline_root.expanduser().resolve()
    output_root = output_root.expanduser().resolve()
    _validate_separate_roots(baseline_root, output_root)
    if not baseline_root.is_dir():
        raise HarnessError(f"Baseline directory does not exist: {baseline_root}")
    benchmark_script = (benchmark_script or _default_benchmark_script()).resolve()
    python = (python or _default_python()).expanduser().absolute()
    if not benchmark_script.is_file():
        raise HarnessError(f"Benchmark script does not exist: {benchmark_script}")
    if not python.is_file():
        raise HarnessError(f"Python executable does not exist: {python}")
    manifest, panel = _load_panel(baseline_root, expected_count)
    item_ids = [item_id for item_id, _, _ in panel]
    integrity = _baseline_integrity(baseline_root, item_ids)
    source_inventory = _runtime_source_inventory(benchmark_script)
    source_inventory_sha = _json_sha256(source_inventory)
    benchmark_sha = source_inventory["benchmark_ami.py"]["sha256"]
    items: list[dict[str, Any]] = []
    for item_id, clip, baseline in panel:
        arguments = _invocation_arguments(baseline_root, clip, baseline)
        invocation = {
            "python": str(python),
            "benchmark_script": str(benchmark_script),
            "benchmark_script_sha256": benchmark_sha,
            "arguments": arguments,
        }
        items.append(
            {
                "id": item_id,
                "meeting_id": baseline["meeting_id"],
                "overlap_speech_ratio": clip.get(
                    "overlap_speech_ratio",
                    clip.get("manual_segment_overlap_speech_ratio"),
                ),
                "participant_component_id": clip.get("participant_component_id"),
                "baseline_result": str(
                    baseline_root / "results" / f"{item_id}.json"
                ),
                "timed_words_artifact": str(
                    output_root / "artifacts" / f"{item_id}.json"
                ),
                "legacy_result": str(
                    output_root / "results" / "legacy" / f"{item_id}.json"
                ),
                "community_result": str(
                    output_root / "results" / "community" / f"{item_id}.json"
                ),
                "invocation": invocation,
                "invocation_sha256": _json_sha256(invocation),
            }
        )
    core: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "purpose": (
            "single-ASR paired legacy-vs-pyannote-community-1 AMI benchmark"
        ),
        "baseline_root": str(baseline_root),
        "output_root": str(output_root),
        "expected_recordings": expected_count,
        "expected_backend": COMMUNITY_BACKEND,
        "expected_model_revision": COMMUNITY_REVISION,
        "expected_speaker_assignment_policy_revision": (
            SPEAKER_ASSIGNMENT_POLICY_REVISION
        ),
        "baseline_integrity": integrity,
        "baseline_integrity_sha256": _json_sha256(integrity),
        "baseline_manifest_sha256": _sha256(baseline_root / "MANIFEST.json"),
        "baseline_aggregate_sha256": _sha256(baseline_root / "aggregate.json"),
        "runtime_source_inventory": source_inventory,
        "runtime_source_inventory_sha256": source_inventory_sha,
        "source_dataset": manifest.get("dataset"),
        "items": items,
    }
    plan = {**core, "plan_sha256": _json_sha256(core), "created_at_utc": _utc_now()}
    output_root.mkdir(parents=True, exist_ok=True)
    plan_path = output_root / PLAN_FILENAME
    if plan_path.exists():
        existing = _require_mapping(_load_json(plan_path), PLAN_FILENAME)
        if existing.get("plan_sha256") == plan["plan_sha256"]:
            return dict(existing)
        produced = (
            list((output_root / "results").rglob("*.json"))
            + list((output_root / "artifacts").rglob("*.json"))
            + list((output_root / "state").rglob("*.json"))
        )
        if not refresh:
            raise HarnessError(
                f"Existing plan differs: {plan_path}. Use --refresh only before results exist."
            )
        if produced:
            raise HarnessError("Refusing to refresh an A/B plan after results/state exist")
    elif any(output_root.iterdir()):
        raise HarnessError(
            f"Output directory is non-empty and has no {PLAN_FILENAME}: {output_root}"
        )
    _write_json_atomic(plan_path, plan)
    return plan


def _load_plan(output_root: Path) -> dict[str, Any]:
    output_root = output_root.expanduser().resolve()
    plan = _require_mapping(_load_json(output_root / PLAN_FILENAME), PLAN_FILENAME)
    if plan.get("schema_version") != SCHEMA_VERSION:
        raise HarnessError("Unsupported A/B plan schema")
    core = {
        key: value
        for key, value in plan.items()
        if key not in {"plan_sha256", "created_at_utc"}
    }
    if plan.get("plan_sha256") != _json_sha256(core):
        raise HarnessError("A/B plan checksum is invalid")
    baseline_root = Path(str(plan["baseline_root"])).resolve()
    planned_output = Path(str(plan["output_root"])).resolve()
    if planned_output != output_root:
        raise HarnessError("A/B plan was moved to a different output directory")
    _validate_separate_roots(baseline_root, output_root)
    if plan.get("expected_backend") != COMMUNITY_BACKEND:
        raise HarnessError("A/B plan does not require Community-1")
    if plan.get("expected_model_revision") != COMMUNITY_REVISION:
        raise HarnessError("A/B plan does not pin the expected Community-1 revision")
    if (
        plan.get("expected_speaker_assignment_policy_revision")
        != SPEAKER_ASSIGNMENT_POLICY_REVISION
    ):
        raise HarnessError("A/B plan does not pin the speaker assignment policy")
    integrity = _require_mapping(plan.get("baseline_integrity"), "baseline_integrity")
    if plan.get("baseline_integrity_sha256") != _json_sha256(integrity):
        raise HarnessError("Baseline integrity inventory checksum is invalid")
    _verify_integrity(baseline_root, {str(k): str(v) for k, v in integrity.items()})
    source_inventory = _verify_runtime_source_inventory(
        plan.get("runtime_source_inventory"),
        expected_sha256=plan.get("runtime_source_inventory_sha256"),
    )
    benchmark_entry = source_inventory["benchmark_ami.py"]
    raw_items = plan.get("items")
    if not isinstance(raw_items, list):
        raise HarnessError("A/B plan items are invalid")
    for raw_item in raw_items:
        item = _require_mapping(raw_item, "plan item")
        invocation = _require_mapping(item.get("invocation"), "plan invocation")
        if not _same_path(
            invocation.get("benchmark_script"), benchmark_entry["path"]
        ) or invocation.get("benchmark_script_sha256") != benchmark_entry["sha256"]:
            raise HarnessError(
                "A/B plan invocation differs from its runtime source inventory"
            )
    return dict(plan)


def _result_and_receipt_valid(
    item: Mapping[str, Any],
    baseline: Mapping[str, Any],
    output_path: Path,
    receipt_path: Path,
    *,
    backend: str,
    artifact_sha256: str,
    word_sequence_sha256: str,
    runtime_source_inventory_sha256: str,
) -> bool:
    if not output_path.is_file() or not receipt_path.is_file():
        return False
    try:
        result = _load_json(output_path)
        validator = (
            _validate_legacy_result
            if backend == "legacy"
            else _validate_community_result
        )
        validator(
            result,
            baseline,
            str(item["id"]),
            artifact_sha256=artifact_sha256,
            word_sequence_sha256=word_sequence_sha256,
        )
        receipt = _require_mapping(_load_json(receipt_path), "receipt")
        return (
            receipt.get("schema_version") == 3
            and receipt.get("invocation_sha256") == item.get("invocation_sha256")
            and receipt.get("backend") == backend
            and receipt.get("artifact_sha256") == artifact_sha256
            and receipt.get("runtime_source_inventory_sha256")
            == runtime_source_inventory_sha256
            and receipt.get("result_sha256") == _sha256(output_path)
        )
    except (HarnessError, OSError, ValueError, TypeError, json.JSONDecodeError):
        return False


def _artifact_details(
    artifact_path: Path,
    baseline: Mapping[str, Any],
    item_id: str,
) -> tuple[str, str]:
    artifact = _validate_timed_word_artifact(
        _load_json(artifact_path), baseline, item_id
    )
    return _sha256(artifact_path), str(artifact["word_sequence_sha256"])


def run_plan(
    output_root: Path,
    *,
    dry_run: bool = False,
    fail_fast: bool = False,
) -> int:
    output_root = output_root.expanduser().resolve()
    plan = _load_plan(output_root)
    baseline_root = Path(str(plan["baseline_root"])).resolve()
    integrity = {
        str(key): str(value)
        for key, value in _require_mapping(
            plan.get("baseline_integrity"), "baseline_integrity"
        ).items()
    }
    items = plan.get("items")
    if not isinstance(items, list) or len(items) != int(plan["expected_recordings"]):
        raise HarnessError("A/B plan item count is invalid")
    failures = 0
    runtime_source_inventory_sha = str(
        plan["runtime_source_inventory_sha256"]
    )
    try:
        for ordinal, raw_item in enumerate(items, start=1):
            # Re-check before every child process so a long resumable run cannot
            # silently mix results from two source revisions.
            _verify_runtime_source_inventory(
                plan.get("runtime_source_inventory"),
                expected_sha256=plan.get("runtime_source_inventory_sha256"),
            )
            item = _require_mapping(raw_item, "plan item")
            item_id = str(item["id"])
            invocation = _require_mapping(item.get("invocation"), f"{item_id}.invocation")
            script = Path(str(invocation["benchmark_script"])).resolve()
            if not script.is_file() or _sha256(script) != invocation.get(
                "benchmark_script_sha256"
            ):
                raise HarnessError(
                    f"{item_id}: benchmark_ami.py changed after plan preparation; refresh the plan"
                )
            arguments = invocation.get("arguments")
            if not isinstance(arguments, list) or not all(
                isinstance(value, str) for value in arguments
            ):
                raise HarnessError(f"{item_id}: invalid planned arguments")
            if arguments.count("--workers") != 1:
                raise HarnessError(f"{item_id}: plan must contain one --workers option")
            worker_index = arguments.index("--workers")
            if worker_index + 1 >= len(arguments) or arguments[worker_index + 1] != "1":
                raise HarnessError(f"{item_id}: plan does not enforce workers=1")
            baseline_path = Path(str(item["baseline_result"])).resolve()
            if not _inside(baseline_path, baseline_root):
                raise HarnessError(f"{item_id}: baseline result path escapes baseline root")
            baseline = _validate_baseline_result(_load_json(baseline_path), item_id)
            artifact_path = Path(str(item["timed_words_artifact"])).resolve()
            if not _inside(artifact_path, output_root):
                raise HarnessError(f"{item_id}: ASR artifact escapes output root")
            result_paths = {
                "legacy": Path(str(item["legacy_result"])).resolve(),
                COMMUNITY_REQUEST: Path(str(item["community_result"])).resolve(),
            }
            if any(not _inside(path, output_root) for path in result_paths.values()):
                raise HarnessError(f"{item_id}: paired result path escapes output root")
            if not artifact_path.exists() and any(
                path.exists() for path in result_paths.values()
            ):
                raise HarnessError(
                    f"{item_id}: paired result exists without its ASR artifact"
                )
            artifact_sha: str | None = None
            sequence_sha: str | None = None
            if artifact_path.exists():
                if not artifact_path.is_file():
                    raise HarnessError(f"{item_id}: ASR artifact is not a file")
                # An existing corrupt artifact is never silently replaced: that
                # could hide a second Whisper decode in a supposedly single-ASR run.
                artifact_sha, sequence_sha = _artifact_details(
                    artifact_path, baseline, item_id
                )

            item_failed = False
            for backend in ("legacy", COMMUNITY_REQUEST):
                _verify_runtime_source_inventory(
                    plan.get("runtime_source_inventory"),
                    expected_sha256=runtime_source_inventory_sha,
                )
                output_path = result_paths[backend]
                receipt_path = output_root / "state" / f"{item_id}.{backend}.json"
                if (
                    artifact_sha is not None
                    and sequence_sha is not None
                    and _result_and_receipt_valid(
                        item,
                        baseline,
                        output_path,
                        receipt_path,
                        backend=backend,
                        artifact_sha256=artifact_sha,
                        word_sequence_sha256=sequence_sha,
                        runtime_source_inventory_sha256=(
                            runtime_source_inventory_sha
                        ),
                    )
                ):
                    print(
                        f"[{ordinal}/{len(items)}] {item_id}/{backend}: valid, skip",
                        flush=True,
                    )
                    continue
                if backend == COMMUNITY_REQUEST and artifact_sha is None:
                    raise HarnessError(
                        f"{item_id}: Community attribution cannot run before ASR decode"
                    )

                artifact_option = (
                    "--timed-words-in"
                    if artifact_sha is not None
                    else "--timed-words-out"
                )
                output_path.parent.mkdir(parents=True, exist_ok=True)
                artifact_path.parent.mkdir(parents=True, exist_ok=True)
                temporary = output_path.with_name(
                    f".{output_path.name}.inprogress-{os.getpid()}"
                )
                command = [
                    str(invocation["python"]),
                    str(script),
                    *arguments,
                    "--diarization-backend",
                    backend,
                    artifact_option,
                    str(artifact_path),
                    "--json-out",
                    str(temporary),
                ]
                if dry_run:
                    print(json.dumps(command, ensure_ascii=False))
                    # The first printed command creates this path; subsequent
                    # commands in the dry-run plan consume it.
                    artifact_sha = artifact_sha or "<created-by-legacy>"
                    sequence_sha = sequence_sha or "<created-by-legacy>"
                    continue

                stdout_path = output_root / "logs" / f"{item_id}.{backend}.stdout.log"
                stderr_path = output_root / "logs" / f"{item_id}.{backend}.stderr.log"
                stdout_path.parent.mkdir(parents=True, exist_ok=True)
                _append_event(
                    output_root / "run.jsonl",
                    event="start",
                    id=item_id,
                    backend=backend,
                    ordinal=ordinal,
                    total=len(items),
                    invocation_sha256=item["invocation_sha256"],
                    runtime_source_inventory_sha256=(
                        runtime_source_inventory_sha
                    ),
                    artifact_mode=artifact_option,
                    command=command,
                )
                print(
                    f"[{ordinal}/{len(items)}] {item_id}/{backend}: start",
                    flush=True,
                )
                environment = os.environ.copy()
                environment["PRETTY_LISTENER_TRANSCRIPTION_WORKERS"] = "1"
                environment["PRETTY_LISTENER_DIARIZATION_STRICT"] = "1"
                started = time.monotonic()
                with stdout_path.open("w", encoding="utf-8") as stdout, stderr_path.open(
                    "w", encoding="utf-8"
                ) as stderr:
                    completed = subprocess.run(
                        command,
                        cwd=script.parent,
                        env=environment,
                        stdout=stdout,
                        stderr=stderr,
                        check=False,
                    )
                wall_seconds = time.monotonic() - started
                reason: str | None = None
                try:
                    _verify_runtime_source_inventory(
                        plan.get("runtime_source_inventory"),
                        expected_sha256=runtime_source_inventory_sha,
                    )
                    if not artifact_path.is_file():
                        raise HarnessError("benchmark did not persist the ASR artifact")
                    artifact_sha, sequence_sha = _artifact_details(
                        artifact_path, baseline, item_id
                    )
                    if completed.returncode != 0:
                        raise HarnessError(
                            f"benchmark exited with {completed.returncode}"
                        )
                    result = _load_json(temporary)
                    validator = (
                        _validate_legacy_result
                        if backend == "legacy"
                        else _validate_community_result
                    )
                    validator(
                        result,
                        baseline,
                        item_id,
                        artifact_sha256=artifact_sha,
                        word_sequence_sha256=sequence_sha,
                    )
                    os.replace(temporary, output_path)
                    _write_json_atomic(
                        receipt_path,
                        {
                            "schema_version": 3,
                            "id": item_id,
                            "backend": backend,
                            "completed_at_utc": _utc_now(),
                            "invocation_sha256": item["invocation_sha256"],
                            "artifact_sha256": artifact_sha,
                            "runtime_source_inventory_sha256": (
                                runtime_source_inventory_sha
                            ),
                            "result_sha256": _sha256(output_path),
                            "exit_code": completed.returncode,
                            "wall_seconds": wall_seconds,
                            "pipeline_elapsed_seconds": result["pipeline"]["elapsed_seconds"],
                            "stdout": str(stdout_path),
                            "stderr": str(stderr_path),
                        },
                    )
                except (
                    HarnessError,
                    OSError,
                    ValueError,
                    TypeError,
                    json.JSONDecodeError,
                ) as exc:
                    reason = str(exc)
                    failures += 1
                    item_failed = True
                finally:
                    temporary.unlink(missing_ok=True)
                _append_event(
                    output_root / "run.jsonl",
                    event="finish" if reason is None else "failure",
                    id=item_id,
                    backend=backend,
                    exit_code=completed.returncode,
                    wall_seconds=wall_seconds,
                    reason=reason,
                )
                if reason is None:
                    print(
                        f"[{ordinal}/{len(items)}] {item_id}/{backend}: "
                        f"ok ({wall_seconds:.2f}s)",
                        flush=True,
                    )
                else:
                    print(
                        f"[{ordinal}/{len(items)}] {item_id}/{backend}: FAILED: {reason}",
                        flush=True,
                    )
                    break
            if item_failed and fail_fast:
                break
    finally:
        _verify_integrity(baseline_root, integrity)
    return 0 if failures == 0 else 1


def _normalized_tokens(text: str) -> list[str]:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    normalized = normalized.replace("’", "'").replace("ʼ", "'")
    return _WORD_RE.findall(normalized)


def _transcript_sha(result: Mapping[str, Any]) -> str:
    pipeline = _require_mapping(result.get("pipeline"), "pipeline")
    utterances = pipeline.get("utterances")
    if not isinstance(utterances, list):
        raise HarnessError("pipeline.utterances must be an array")
    tokens: list[str] = []
    for utterance in utterances:
        utterance = _require_mapping(utterance, "utterance")
        tokens.extend(_normalized_tokens(str(utterance.get("text", ""))))
    return _json_sha256(tokens)


def _edit_signature(result: Mapping[str, Any], key: str) -> tuple[int, ...]:
    metric = _require_mapping(
        _require_mapping(result.get("metrics"), "metrics").get(key), f"metrics.{key}"
    )
    return tuple(int(metric[name]) for name in _EDIT_KEYS)


def _wer_exact(baseline: Mapping[str, Any], community: Mapping[str, Any]) -> bool:
    return (
        _edit_signature(baseline, "wer") == _edit_signature(community, "wer")
        and _edit_signature(baseline, "wer_without_fillers")
        == _edit_signature(community, "wer_without_fillers")
        and _transcript_sha(baseline) == _transcript_sha(community)
    )


def _metric(result: Mapping[str, Any], key: str, *, legacy: bool = False) -> Mapping[str, Any]:
    metrics = _require_mapping(result.get("metrics"), "metrics")
    if key == "exclusive_diarization" and legacy and key not in metrics:
        return _require_mapping(metrics.get("diarization"), "metrics.diarization")
    return _require_mapping(metrics.get(key), f"metrics.{key}")


def _rate(metric: Mapping[str, Any]) -> float:
    return _finite(metric.get("error_rate"), "metric.error_rate")


def _outcome(delta: float, tolerance: float = 1e-12) -> str:
    if delta < -tolerance:
        return "win"
    if delta > tolerance:
        return "loss"
    return "tie"


def _speaker_counts(result: Mapping[str, Any]) -> dict[str, int]:
    metrics = _require_mapping(result.get("metrics"), "metrics")
    cpwer = _require_mapping(metrics.get("cpwer"), "metrics.cpwer")
    reference = _require_mapping(result.get("reference"), "reference")
    pipeline = _require_mapping(result.get("pipeline"), "pipeline")
    utterances = pipeline.get("utterances")
    if not isinstance(utterances, list):
        raise HarnessError("pipeline.utterances must be an array")
    labels = {
        str(_require_mapping(item, "utterance").get("speaker"))
        for item in utterances
        if _require_mapping(item, "utterance").get("speaker") not in (None, "", "unknown")
    }
    unknown = any(
        _require_mapping(item, "utterance").get("speaker") == "unknown"
        for item in utterances
    )
    return {
        "reference": int(reference.get("speaker_count", cpwer.get("reference_speakers", 0))),
        "cpwer_streams": int(cpwer.get("hypothesis_speakers", 0)),
        "detected_clusters": int(pipeline.get("detected_cluster_count", 0)),
        "final_known_labels": len(labels),
        "final_streams": len(labels) + int(unknown),
    }


_REPORT_METRICS = {
    "primary_regular_der": "diarization",
    "exclusive_der": "exclusive_diarization",
    "ui_der": "ui_diarization",
    "cpwer": "cpwer",
}
_ASR_REPORT_METRICS = {
    "wer": "wer",
    "wer_without_fillers": "wer_without_fillers",
}
_SUMMARY_METRICS = {**_ASR_REPORT_METRICS, **_REPORT_METRICS}
_EDIT_REPORT_METRICS = {"wer", "wer_without_fillers", "cpwer"}


def _micro(metrics: Sequence[Mapping[str, Any]], *, edit: bool) -> float:
    if edit:
        numerator = sum(float(metric["errors"]) for metric in metrics)
        denominator = sum(float(metric["reference_words"]) for metric in metrics)
    else:
        numerator = sum(float(metric["error_time"]) for metric in metrics)
        denominator = sum(float(metric["reference_speaker_time"]) for metric in metrics)
    return numerator / denominator if denominator else 0.0


def _percentile(values: Sequence[float], probability: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * probability
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    fraction = position - lower
    return ordered[lower] * (1.0 - fraction) + ordered[upper] * fraction


def _bootstrap(
    rows: Sequence[Mapping[str, Any]],
    repetitions: int,
) -> dict[str, Any]:
    if repetitions <= 0:
        return {"settings": {"replicates": 0, "seed": BOOTSTRAP_SEED}}
    ordered = sorted(
        rows,
        key=lambda row: (
            float(row.get("overlap_speech_ratio") or 0.0),
            str(row["id"]),
        ),
    )
    strata: list[list[Mapping[str, Any]]] = [[], [], []]
    for index, row in enumerate(ordered):
        strata[min(2, (3 * index) // max(1, len(ordered)))].append(row)
    rng = random.Random(BOOTSTRAP_SEED)
    samples = {name: [] for name in _REPORT_METRICS}
    for _ in range(repetitions):
        sampled: list[Mapping[str, Any]] = []
        for stratum in strata:
            sampled.extend(stratum[rng.randrange(len(stratum))] for _ in stratum)
        for report_name in _REPORT_METRICS:
            old_metrics = [row["_metrics"][report_name]["baseline"] for row in sampled]
            new_metrics = [row["_metrics"][report_name]["community"] for row in sampled]
            edit = report_name == "cpwer"
            samples[report_name].append(
                _micro(new_metrics, edit=edit) - _micro(old_metrics, edit=edit)
            )
    output: dict[str, Any] = {}
    for name, values in samples.items():
        negative = sum(value < -1e-12 for value in values)
        ties = sum(abs(value) <= 1e-12 for value in values)
        output[name] = {
            "lower_95": _percentile(values, 0.025),
            "upper_95": _percentile(values, 0.975),
            "probability_community_better": (negative + 0.5 * ties) / len(values),
            "valid_replicates": len(values),
        }
    output["settings"] = {
        "replicates": repetitions,
        "seed": BOOTSTRAP_SEED,
        "confidence_level": 0.95,
        "interval": "paired percentile",
        "resampling": "paired clips with replacement within overlap-rank terciles",
        "stratum_sizes": [len(stratum) for stratum in strata],
        "scope_warning": (
            "The frozen panel is deliberately stratified, not a random AMI sample; "
            "intervals describe paired panel stability, not corpus-wide uncertainty."
        ),
    }
    return output


def _count_summary(rows: Sequence[Mapping[str, Any]], side: str) -> dict[str, Any]:
    values = [row["speakers"][side] for row in rows]
    output: dict[str, Any] = {"recordings": len(values)}
    for key in ("cpwer_streams", "detected_clusters", "final_known_labels", "final_streams"):
        differences = [int(item[key]) - int(item["reference"]) for item in values]
        exact = sum(value == 0 for value in differences)
        output[key] = {
            "exact": exact,
            "accuracy": exact / len(values) if values else None,
            "mean_absolute_error": statistics.fmean(abs(value) for value in differences)
            if differences
            else None,
            "mean_signed_error": statistics.fmean(differences) if differences else None,
        }
    return output


def compare_plan(
    output_root: Path,
    *,
    bootstrap_repetitions: int = 20_000,
) -> dict[str, Any]:
    output_root = output_root.expanduser().resolve()
    plan = _load_plan(output_root)
    baseline_root = Path(str(plan["baseline_root"])).resolve()
    raw_items = plan.get("items")
    if not isinstance(raw_items, list):
        raise HarnessError("A/B plan items are invalid")
    rows: list[dict[str, Any]] = []
    revisions: set[str] = set()
    for raw_item in raw_items:
        item = _require_mapping(raw_item, "plan item")
        item_id = str(item["id"])
        frozen_baseline = _validate_baseline_result(
            _load_json(Path(str(item["baseline_result"]))), item_id
        )
        artifact_path = Path(str(item["timed_words_artifact"]))
        if not artifact_path.is_file():
            raise HarnessError(f"Missing timed-word artifact: {artifact_path}")
        artifact = _validate_timed_word_artifact(
            _load_json(artifact_path), frozen_baseline, item_id
        )
        artifact_sha = _sha256(artifact_path)
        sequence_sha = str(artifact["word_sequence_sha256"])
        legacy_path = Path(str(item["legacy_result"]))
        if not legacy_path.is_file():
            raise HarnessError(f"Missing paired legacy result: {legacy_path}")
        baseline = _validate_legacy_result(
            _load_json(legacy_path),
            frozen_baseline,
            item_id,
            artifact_sha256=artifact_sha,
            word_sequence_sha256=sequence_sha,
        )
        community_path = Path(str(item["community_result"]))
        if not community_path.is_file():
            raise HarnessError(f"Missing Community result: {community_path}")
        community = _validate_community_result(
            _load_json(community_path),
            frozen_baseline,
            item_id,
            artifact_sha256=artifact_sha,
            word_sequence_sha256=sequence_sha,
        )
        revision = str(community["pipeline"]["diarization_model_revision"])
        revisions.add(revision)
        metrics: dict[str, Any] = {}
        public_metrics: dict[str, Any] = {}
        for report_name, result_key in _SUMMARY_METRICS.items():
            old_metric = _metric(baseline, result_key, legacy=True)
            new_metric = _metric(community, result_key)
            delta = _rate(new_metric) - _rate(old_metric)
            metrics[report_name] = {
                "baseline": old_metric,
                "community": new_metric,
            }
            public_metrics[report_name] = {
                "baseline": _rate(old_metric),
                "community": _rate(new_metric),
                "delta": delta,
                "outcome": _outcome(delta),
            }
            if report_name in _ASR_REPORT_METRICS:
                public_metrics[report_name]["exact"] = (
                    _edit_signature(baseline, result_key)
                    == _edit_signature(community, result_key)
                )
        old_pipeline = baseline["pipeline"]
        new_pipeline = community["pipeline"]
        rows.append(
            {
                "id": item_id,
                "meeting_id": baseline["meeting_id"],
                "overlap_speech_ratio": item.get("overlap_speech_ratio"),
                "wer_exact": _wer_exact(baseline, community),
                "timed_words_artifact_sha256": artifact_sha,
                "timed_word_sequence_sha256": sequence_sha,
                "baseline_transcript_sha256": _transcript_sha(baseline),
                "community_transcript_sha256": _transcript_sha(community),
                "metrics": public_metrics,
                "speakers": {
                    "baseline": _speaker_counts(baseline),
                    "community": _speaker_counts(community),
                },
                "community_assignment": {
                    "policy_revision": new_pipeline[
                        "speaker_assignment_policy_revision"
                    ],
                    "detected_clusters": int(
                        new_pipeline["detected_cluster_count"]
                    ),
                    "attributed_clusters": int(
                        new_pipeline["attributed_local_cluster_count"]
                    ),
                    "final_streams": int(
                        new_pipeline["final_speaker_stream_count"]
                    ),
                    "cluster_to_final_speaker": new_pipeline[
                        "cluster_to_final_speaker"
                    ],
                    "authoritative_cluster_collapses": new_pipeline[
                        "authoritative_cluster_collapses"
                    ],
                },
                "runtime": {
                    "baseline_elapsed_seconds": float(old_pipeline["elapsed_seconds"]),
                    "community_elapsed_seconds": float(new_pipeline["elapsed_seconds"]),
                    "baseline_rtf": float(old_pipeline["elapsed_seconds"])
                    / float(old_pipeline["duration_seconds"]),
                    "community_rtf": float(new_pipeline["elapsed_seconds"])
                    / float(new_pipeline["duration_seconds"]),
                },
                "_metrics": metrics,
            }
        )
    if revisions != {COMMUNITY_REVISION}:
        raise HarnessError(f"Community results use inconsistent revisions: {revisions}")
    metric_summary: dict[str, Any] = {}
    for report_name in _SUMMARY_METRICS:
        old_metrics = [row["_metrics"][report_name]["baseline"] for row in rows]
        new_metrics = [row["_metrics"][report_name]["community"] for row in rows]
        edit = report_name in _EDIT_REPORT_METRICS
        baseline_micro = _micro(old_metrics, edit=edit)
        community_micro = _micro(new_metrics, edit=edit)
        outcomes = [row["metrics"][report_name]["outcome"] for row in rows]
        metric_summary[report_name] = {
            "micro": {
                "baseline": baseline_micro,
                "community": community_micro,
                "delta": community_micro - baseline_micro,
            },
            "macro": {
                "baseline": statistics.fmean(_rate(metric) for metric in old_metrics),
                "community": statistics.fmean(_rate(metric) for metric in new_metrics),
                "mean_paired_delta": statistics.fmean(
                    row["metrics"][report_name]["delta"] for row in rows
                ),
            },
            "win_tie_loss": {
                "wins": outcomes.count("win"),
                "ties": outcomes.count("tie"),
                "losses": outcomes.count("loss"),
                "definition": "Community is a win when its error rate is lower",
            },
        }
        if report_name in _ASR_REPORT_METRICS:
            metric_summary[report_name]["invariant_across_backends"] = all(
                bool(row["metrics"][report_name]["exact"])
                for row in rows
            )
    bootstrap = _bootstrap(rows, bootstrap_repetitions)
    for report_name in _REPORT_METRICS:
        bootstrap[report_name]["point_delta"] = metric_summary[report_name]["micro"]["delta"]
    wer_mismatches = [str(row["id"]) for row in rows if not row["wer_exact"]]
    duration = sum(
        float(
            _load_json(Path(str(item["baseline_result"]))) ["pipeline"]["duration_seconds"]
        )
        for item in raw_items
    )
    baseline_elapsed = sum(row["runtime"]["baseline_elapsed_seconds"] for row in rows)
    community_elapsed = sum(row["runtime"]["community_elapsed_seconds"] for row in rows)
    public_rows = [
        {key: value for key, value in row.items() if key != "_metrics"} for row in rows
    ]
    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generated_at_utc": _utc_now(),
        "complete": len(rows) == int(plan["expected_recordings"]),
        "expected_recordings": int(plan["expected_recordings"]),
        "completed_recordings": len(rows),
        "isolated_diarization_ab_valid": not wer_mismatches,
        "wer_exact_recordings": len(rows) - len(wer_mismatches),
        "wer_mismatch_recordings": wer_mismatches,
        "community_backend": COMMUNITY_BACKEND,
        "community_model_revision": COMMUNITY_REVISION,
        "speaker_assignment_policy_revision": (
            SPEAKER_ASSIGNMENT_POLICY_REVISION
        ),
        "baseline_root": str(baseline_root),
        "community_output_root": str(output_root),
        "baseline_integrity_sha256": plan["baseline_integrity_sha256"],
        "runtime_source_inventory": plan["runtime_source_inventory"],
        "runtime_source_inventory_sha256": plan[
            "runtime_source_inventory_sha256"
        ],
        "plan_sha256": plan["plan_sha256"],
        "exclusive_baseline_definition": (
            "Legacy has no separate overlap-aware timeline; its historical planned "
            "diarization metric is used as the legacy exclusive comparator."
        ),
        "paired_method": (
            "Each clip is decoded by Whisper exactly once into a persisted, "
            "checksum-pinned timed-word artifact. Fresh legacy and Community-1 "
            "diarization passes attribute that identical artifact independently. "
            "The frozen historical baseline is read-only input/provenance, not the "
            "paired ASR comparator."
        ),
        "metrics": metric_summary,
        "speaker_counts": {
            "baseline": _count_summary(rows, "baseline"),
            "community": _count_summary(rows, "community"),
        },
        "runtime": {
            "duration_seconds": duration,
            "baseline_elapsed_seconds": baseline_elapsed,
            "community_elapsed_seconds": community_elapsed,
            "baseline_rtf": baseline_elapsed / duration if duration else None,
            "community_rtf": community_elapsed / duration if duration else None,
            "note": (
                "Each clip is a separate cold process for crash isolation/resume; "
                "runtime includes one Community model load per clip and is not the "
                "persistent desktop-worker steady-state latency."
            ),
        },
        "paired_bootstrap": bootstrap,
        "per_file": public_rows,
    }
    _verify_integrity(
        baseline_root,
        {
            str(key): str(value)
            for key, value in _require_mapping(
                plan.get("baseline_integrity"), "baseline_integrity"
            ).items()
        },
    )
    _verify_runtime_source_inventory(
        plan.get("runtime_source_inventory"),
        expected_sha256=plan.get("runtime_source_inventory_sha256"),
    )
    _write_json_atomic(output_root / "comparison.json", report)
    _write_text_atomic(output_root / "COMPARISON.md", markdown_report(report))
    return report


def _percent(value: Any) -> str:
    return "n/a" if value is None else f"{100.0 * float(value):.2f}%"


def _points(value: Any) -> str:
    return "n/a" if value is None else f"{100.0 * float(value):+.2f} pp"


def markdown_report(report: Mapping[str, Any]) -> str:
    lines = [
        "# Legacy vs pyannote Community-1: paired AMI panel",
        "",
        f"Completed: **{report['completed_recordings']}/{report['expected_recordings']}**. "
        f"Community revision: `{report['community_model_revision']}`.",
        f"Speaker assignment policy: "
        f"`{report['speaker_assignment_policy_revision']}`.",
        f"Runtime source inventory: **{len(report['runtime_source_inventory'])} files**, "
        f"checksum `{report['runtime_source_inventory_sha256']}`.",
        "",
        "The same audio/reference files and ASR settings are enforced per recording. "
        "Lower error is better; delta is Community minus legacy.",
        "",
        "## Aggregate",
        "",
        "| Metric | Legacy micro | Community micro | Delta | W/T/L | Paired 95% CI for delta | P(Community better) |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    labels = {
        "primary_regular_der": "Primary regular DER",
        "exclusive_der": "Exclusive DER",
        "ui_der": "UI DER",
        "cpwer": "cpWER",
    }
    for key, label in labels.items():
        metric = report["metrics"][key]
        micro = metric["micro"]
        counts = metric["win_tie_loss"]
        interval = report["paired_bootstrap"][key]
        lines.append(
            f"| {label} | {_percent(micro['baseline'])} | {_percent(micro['community'])} | "
            f"{_points(micro['delta'])} | {counts['wins']}/{counts['ties']}/{counts['losses']} | "
            f"{_points(interval['lower_95'])} to {_points(interval['upper_95'])} | "
            f"{_percent(interval['probability_community_better'])} |"
        )
    lines.extend(
        [
            "",
            "## ASR isolation check",
            "",
            f"Exact WER/counts and normalized transcript: **{report['wer_exact_recordings']}/"
            f"{report['completed_recordings']}**. Isolated diarization A/B valid: "
            f"**{'yes' if report['isolated_diarization_ab_valid'] else 'NO'}**.",
            "",
            "| Metric | Legacy micro | Community micro | Delta | Legacy macro | Community macro | W/T/L | Exact invariant |",
            "|---|---:|---:|---:|---:|---:|---:|:---:|",
        ]
    )
    for key, label in (
        ("wer", "WER"),
        ("wer_without_fillers", "WER without fillers"),
    ):
        metric = report["metrics"][key]
        micro = metric["micro"]
        macro = metric["macro"]
        counts = metric["win_tie_loss"]
        lines.append(
            f"| {label} | {_percent(micro['baseline'])} | "
            f"{_percent(micro['community'])} | {_points(micro['delta'])} | "
            f"{_percent(macro['baseline'])} | {_percent(macro['community'])} | "
            f"{counts['wins']}/{counts['ties']}/{counts['losses']} | "
            f"{'yes' if metric['invariant_across_backends'] else 'NO'} |"
        )
    if report["wer_mismatch_recordings"]:
        lines.append(
            "WER drift (must be investigated before attributing cpWER changes only to "
            "diarization): " + ", ".join(f"`{value}`" for value in report["wer_mismatch_recordings"])
        )
    lines.extend(
        [
            "",
            "## Per recording",
            "",
            "| Recording | WER exact | Regular DER L→C (Δ) | Exclusive DER L→C (Δ) | UI DER L→C (Δ) | cpWER L→C (Δ) | Ref spk | cp streams L/C | clusters L/C | labels L/C | C raw/attributed/final |",
            "|---|:---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for row in report["per_file"]:
        def pair(name: str) -> str:
            value = row["metrics"][name]
            return (
                f"{_percent(value['baseline'])}→{_percent(value['community'])} "
                f"({_points(value['delta'])})"
            )

        old = row["speakers"]["baseline"]
        new = row["speakers"]["community"]
        assignment = row["community_assignment"]
        lines.append(
            f"| {row['id']} | {'yes' if row['wer_exact'] else 'NO'} | "
            f"{pair('primary_regular_der')} | {pair('exclusive_der')} | "
            f"{pair('ui_der')} | {pair('cpwer')} | {old['reference']} | "
            f"{old['cpwer_streams']}/{new['cpwer_streams']} | "
            f"{old['detected_clusters']}/{new['detected_clusters']} | "
            f"{old['final_known_labels']}/{new['final_known_labels']} | "
            f"{assignment['detected_clusters']}/"
            f"{assignment['attributed_clusters']}/"
            f"{assignment['final_streams']} |"
        )
    lines.extend(["", "## Speaker-count accuracy", ""])
    for side, label in (("baseline", "Legacy"), ("community", "Community-1")):
        counts = report["speaker_counts"][side]
        lines.append(
            f"- {label}: cpWER streams {counts['cpwer_streams']['exact']}/"
            f"{counts['recordings']}; clusters {counts['detected_clusters']['exact']}/"
            f"{counts['recordings']}; known labels {counts['final_known_labels']['exact']}/"
            f"{counts['recordings']}."
        )
    lines.extend(
        [
            "",
            "## Method notes",
            "",
            f"- {report['exclusive_baseline_definition']}",
            f"- Speaker assignment policy: "
            f"`{report['speaker_assignment_policy_revision']}`; distinct attributed "
            "Community clusters are required to retain distinct final speakers.",
            f"- {report['paired_bootstrap']['settings']['scope_warning']}",
            f"- {report['runtime']['note']}",
            "- Source baseline is checksum-verified before and after all operations; "
            "all Community artifacts live under the separate output root.",
            "- Transitive benchmark runtime sources are checksum-pinned by the A/B "
            "plan and revalidated during run and comparison.",
            "",
        ]
    )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    prepare = subparsers.add_parser("prepare", help="Verify baseline and create immutable A/B plan")
    prepare.add_argument("--baseline", default=str(DEFAULT_BASELINE))
    prepare.add_argument("--output", default=str(DEFAULT_OUTPUT))
    prepare.add_argument("--expected-count", type=int, default=DEFAULT_EXPECTED_COUNT)
    prepare.add_argument("--benchmark-script")
    prepare.add_argument("--python")
    prepare.add_argument("--refresh", action="store_true")
    run = subparsers.add_parser("run", help="Run/resume Community-1 sequentially")
    run.add_argument("--output", default=str(DEFAULT_OUTPUT))
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--fail-fast", action="store_true")
    compare = subparsers.add_parser("compare", help="Validate and produce paired statistics")
    compare.add_argument("--output", default=str(DEFAULT_OUTPUT))
    compare.add_argument("--bootstrap-repetitions", type=int, default=20_000)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "prepare":
        plan = prepare_plan(
            Path(args.baseline),
            Path(args.output),
            expected_count=args.expected_count,
            benchmark_script=Path(args.benchmark_script) if args.benchmark_script else None,
            python=Path(args.python) if args.python else None,
            refresh=args.refresh,
        )
        print(
            f"Prepared {len(plan['items'])} paired invocations: "
            f"{Path(args.output).expanduser().resolve() / PLAN_FILENAME}"
        )
        return 0
    if args.command == "run":
        return run_plan(Path(args.output), dry_run=args.dry_run, fail_fast=args.fail_fast)
    report = compare_plan(
        Path(args.output), bootstrap_repetitions=args.bootstrap_repetitions
    )
    print(f"Comparison: {Path(args.output).expanduser().resolve() / 'comparison.json'}")
    if not report["isolated_diarization_ab_valid"]:
        print(
            "A/B validation failed: WER/transcript drift detected; see COMPARISON.md",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (HarnessError, FileNotFoundError, json.JSONDecodeError, OSError, ValueError) as exc:
        print(f"benchmark_ami_ab.py: error: {exc}", file=sys.stderr)
        raise SystemExit(2)
