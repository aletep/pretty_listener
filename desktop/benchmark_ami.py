from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, replace
import hashlib
import itertools
import json
import math
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Callable, Mapping, Sequence
import unicodedata
import xml.etree.ElementTree as ET


_WORD_RE = re.compile(r"[^\W_]+(?:'[^\W_]+)*", re.UNICODE)
_FILLERS = frozenset(
    {
        "ah",
        "eh",
        "er",
        "erm",
        "hm",
        "hmm",
        "mm",
        "mhm",
        "uh",
        "uhh",
        "um",
        "umm",
    }
)

_COMMUNITY_BACKEND_REQUEST = "community"
_COMMUNITY_BACKEND_ACTUAL = "pyannote-community-1"
_LEGACY_BACKEND = "legacy"
SPEAKER_ASSIGNMENT_POLICY_REVISION = "community-authoritative-injective-v1"


@dataclass(frozen=True)
class TimedWord:
    speaker: str
    started_at: float
    ended_at: float
    text: str


@dataclass(frozen=True)
class DiarizationSegment:
    speaker: str
    started_at: float
    ended_at: float


@dataclass(frozen=True)
class EditCounts:
    substitutions: int = 0
    deletions: int = 0
    insertions: int = 0

    @property
    def errors(self) -> int:
        return self.substitutions + self.deletions + self.insertions

    def __add__(self, other: EditCounts) -> EditCounts:
        return EditCounts(
            substitutions=self.substitutions + other.substitutions,
            deletions=self.deletions + other.deletions,
            insertions=self.insertions + other.insertions,
        )


@dataclass(frozen=True)
class WordErrorScore:
    substitutions: int
    deletions: int
    insertions: int
    reference_words: int
    hypothesis_words: int

    @property
    def errors(self) -> int:
        return self.substitutions + self.deletions + self.insertions

    @property
    def error_rate(self) -> float | None:
        if self.reference_words <= 0:
            return 0.0 if self.errors == 0 else None
        return self.errors / self.reference_words

    def to_dict(self) -> dict[str, object]:
        return {
            **asdict(self),
            "errors": self.errors,
            "error_rate": self.error_rate,
        }


@dataclass(frozen=True)
class CpWerScore:
    substitutions: int
    deletions: int
    insertions: int
    reference_words: int
    hypothesis_words: int
    reference_speakers: int
    hypothesis_speakers: int
    speaker_mapping: dict[str, str | None]

    @property
    def errors(self) -> int:
        return self.substitutions + self.deletions + self.insertions

    @property
    def error_rate(self) -> float | None:
        if self.reference_words <= 0:
            return 0.0 if self.errors == 0 else None
        return self.errors / self.reference_words

    def to_dict(self) -> dict[str, object]:
        return {
            **asdict(self),
            "errors": self.errors,
            "error_rate": self.error_rate,
        }


@dataclass(frozen=True)
class DerScore:
    missed_speech: float
    false_alarm: float
    speaker_confusion: float
    reference_speaker_time: float
    scored_time: float
    speaker_mapping: dict[str, str | None]

    @property
    def error_time(self) -> float:
        return self.missed_speech + self.false_alarm + self.speaker_confusion

    @property
    def error_rate(self) -> float | None:
        if self.reference_speaker_time <= 0:
            return 0.0 if self.error_time <= 0 else None
        return self.error_time / self.reference_speaker_time

    def to_dict(self) -> dict[str, object]:
        return {
            **asdict(self),
            "error_time": self.error_time,
            "error_rate": self.error_rate,
        }


def normalize_tokens(text: str, *, drop_fillers: bool = False) -> list[str]:
    """Return deterministic Unicode-aware ASR scoring tokens.

    Punctuation and underscores are ignored, case is folded, compatibility
    characters are normalized, and apostrophes inside a word are preserved.
    """

    normalized = unicodedata.normalize("NFKC", text).casefold()
    normalized = normalized.replace("’", "'").replace("ʼ", "'")
    tokens = _WORD_RE.findall(normalized)
    if drop_fillers:
        return [token for token in tokens if token not in _FILLERS]
    return tokens


def normalize_text(text: str, *, drop_fillers: bool = False) -> str:
    return " ".join(normalize_tokens(text, drop_fillers=drop_fillers))


def edit_distance(
    reference: Sequence[str],
    hypothesis: Sequence[str],
) -> EditCounts:
    """Levenshtein distance with its substitution/deletion/insertion split."""

    previous = [EditCounts(insertions=index) for index in range(len(hypothesis) + 1)]
    for ref_index, ref_token in enumerate(reference, start=1):
        current = [EditCounts(deletions=ref_index)]
        for hyp_index, hyp_token in enumerate(hypothesis, start=1):
            if ref_token == hyp_token:
                current.append(previous[hyp_index - 1])
                continue
            diagonal = previous[hyp_index - 1]
            above = previous[hyp_index]
            left = current[hyp_index - 1]
            candidates = (
                EditCounts(
                    diagonal.substitutions + 1,
                    diagonal.deletions,
                    diagonal.insertions,
                ),
                EditCounts(
                    above.substitutions,
                    above.deletions + 1,
                    above.insertions,
                ),
                EditCounts(
                    left.substitutions,
                    left.deletions,
                    left.insertions + 1,
                ),
            )
            current.append(
                min(
                    enumerate(candidates),
                    key=lambda item: (item[1].errors, item[0]),
                )[1]
            )
        previous = current
    return previous[-1]


def _coerce_tokens(
    value: str | Sequence[str],
    *,
    drop_fillers: bool,
) -> list[str]:
    if isinstance(value, str):
        return normalize_tokens(value, drop_fillers=drop_fillers)
    return list(
        itertools.chain.from_iterable(
            normalize_tokens(str(token), drop_fillers=drop_fillers)
            for token in value
        )
    )


def word_error_rate(
    reference: str | Sequence[str],
    hypothesis: str | Sequence[str],
    *,
    drop_fillers: bool = False,
) -> WordErrorScore:
    reference_tokens = _coerce_tokens(reference, drop_fillers=drop_fillers)
    hypothesis_tokens = _coerce_tokens(hypothesis, drop_fillers=drop_fillers)
    counts = edit_distance(reference_tokens, hypothesis_tokens)
    return WordErrorScore(
        substitutions=counts.substitutions,
        deletions=counts.deletions,
        insertions=counts.insertions,
        reference_words=len(reference_tokens),
        hypothesis_words=len(hypothesis_tokens),
    )


def _minimum_assignment(costs: Sequence[Sequence[float]]) -> list[tuple[int, int]]:
    """Minimum-cost square assignment using the Hungarian algorithm."""

    size = len(costs)
    if size == 0:
        return []
    if any(len(row) != size for row in costs):
        raise ValueError("Assignment cost matrix must be square.")
    row_potential = [0.0] * (size + 1)
    column_potential = [0.0] * (size + 1)
    matched_row = [0] * (size + 1)
    predecessor = [0] * (size + 1)
    for row in range(1, size + 1):
        matched_row[0] = row
        column = 0
        minimum = [math.inf] * (size + 1)
        used = [False] * (size + 1)
        while True:
            used[column] = True
            active_row = matched_row[column]
            delta = math.inf
            next_column = 0
            for candidate in range(1, size + 1):
                if used[candidate]:
                    continue
                reduced = (
                    float(costs[active_row - 1][candidate - 1])
                    - row_potential[active_row]
                    - column_potential[candidate]
                )
                if reduced < minimum[candidate]:
                    minimum[candidate] = reduced
                    predecessor[candidate] = column
                if minimum[candidate] < delta:
                    delta = minimum[candidate]
                    next_column = candidate
            for candidate in range(size + 1):
                if used[candidate]:
                    row_potential[matched_row[candidate]] += delta
                    column_potential[candidate] -= delta
                else:
                    minimum[candidate] -= delta
            column = next_column
            if matched_row[column] == 0:
                break
        while True:
            previous_column = predecessor[column]
            matched_row[column] = matched_row[previous_column]
            column = previous_column
            if column == 0:
                break
    return sorted(
        (matched_row[column] - 1, column - 1)
        for column in range(1, size + 1)
    )


def concatenated_permutation_wer(
    reference_by_speaker: Mapping[str, str | Sequence[str]],
    hypothesis_by_speaker: Mapping[str, str | Sequence[str]],
    *,
    drop_fillers: bool = False,
) -> CpWerScore:
    """Compute cpWER with an optimal one-to-one speaker permutation."""

    reference_labels = sorted(reference_by_speaker, key=str)
    hypothesis_labels = sorted(hypothesis_by_speaker, key=str)
    reference_tokens = [
        _coerce_tokens(reference_by_speaker[label], drop_fillers=drop_fillers)
        for label in reference_labels
    ]
    hypothesis_tokens = [
        _coerce_tokens(hypothesis_by_speaker[label], drop_fillers=drop_fillers)
        for label in hypothesis_labels
    ]
    size = max(len(reference_labels), len(hypothesis_labels))
    if size == 0:
        return CpWerScore(0, 0, 0, 0, 0, 0, 0, {})
    pair_counts: list[list[EditCounts]] = []
    for row in range(size):
        ref = reference_tokens[row] if row < len(reference_tokens) else []
        pair_counts.append(
            [
                edit_distance(
                    ref,
                    hypothesis_tokens[column]
                    if column < len(hypothesis_tokens)
                    else [],
                )
                for column in range(size)
            ]
        )
    assignment = _minimum_assignment(
        [[counts.errors for counts in row] for row in pair_counts]
    )
    total = EditCounts()
    mapping: dict[str, str | None] = {}
    for row, column in assignment:
        total += pair_counts[row][column]
        if row < len(reference_labels):
            mapping[reference_labels[row]] = (
                hypothesis_labels[column]
                if column < len(hypothesis_labels)
                else None
            )
    return CpWerScore(
        substitutions=total.substitutions,
        deletions=total.deletions,
        insertions=total.insertions,
        reference_words=sum(map(len, reference_tokens)),
        hypothesis_words=sum(map(len, hypothesis_tokens)),
        reference_speakers=len(reference_labels),
        hypothesis_speakers=len(hypothesis_labels),
        speaker_mapping=mapping,
    )


def _active_speakers(
    segments: Sequence[DiarizationSegment],
    instant: float,
) -> set[str]:
    return {
        segment.speaker
        for segment in segments
        if segment.started_at <= instant < segment.ended_at
    }


def _inside_any(
    instant: float,
    intervals: Sequence[tuple[float, float]],
) -> bool:
    return any(start <= instant < end for start, end in intervals)


def diarization_error_rate(
    reference: Sequence[DiarizationSegment],
    hypothesis: Sequence[DiarizationSegment],
    *,
    collar: float = 0.25,
    ignore_overlap: bool = True,
    evaluation_start: float = 0.0,
    evaluation_end: float | None = None,
) -> DerScore:
    """Compute a duration-exact, optimally mapped diarization error rate.

    DER uses the usual miss + false alarm + speaker confusion decomposition.
    A one-to-one speaker mapping is learned from reference/hypothesis overlap.
    """

    valid_reference = [
        item for item in reference if item.ended_at > item.started_at
    ]
    valid_hypothesis = [
        item for item in hypothesis if item.ended_at > item.started_at
    ]
    if evaluation_end is None:
        evaluation_end = max(
            [evaluation_start]
            + [item.ended_at for item in valid_reference]
            + [item.ended_at for item in valid_hypothesis]
        )
    if evaluation_end <= evaluation_start:
        return DerScore(0.0, 0.0, 0.0, 0.0, 0.0, {})

    collar = max(0.0, collar)
    excluded = [
        (
            max(evaluation_start, boundary - collar),
            min(evaluation_end, boundary + collar),
        )
        for boundary in {
            value
            for item in valid_reference
            for value in (item.started_at, item.ended_at)
        }
        if collar > 0
    ]
    boundaries = {
        evaluation_start,
        evaluation_end,
        *(
            max(evaluation_start, min(evaluation_end, value))
            for item in valid_reference + valid_hypothesis
            for value in (item.started_at, item.ended_at)
        ),
        *(
            max(evaluation_start, min(evaluation_end, value))
            for interval in excluded
            for value in interval
        ),
    }
    ordered = sorted(boundaries)
    frames: list[tuple[float, set[str], set[str]]] = []
    for start, end in zip(ordered, ordered[1:]):
        if end <= start:
            continue
        midpoint = (start + end) / 2.0
        if _inside_any(midpoint, excluded):
            continue
        ref_active = _active_speakers(valid_reference, midpoint)
        hyp_active = _active_speakers(valid_hypothesis, midpoint)
        if ignore_overlap and len(ref_active) > 1:
            continue
        frames.append((end - start, ref_active, hyp_active))

    reference_labels = sorted(
        {speaker for _, active, _ in frames for speaker in active}, key=str
    )
    hypothesis_labels = sorted(
        {speaker for _, _, active in frames for speaker in active}, key=str
    )
    size = max(len(reference_labels), len(hypothesis_labels))
    mapping: dict[str, str | None] = {}
    if size:
        overlap = [[0.0] * size for _ in range(size)]
        ref_index = {label: index for index, label in enumerate(reference_labels)}
        hyp_index = {label: index for index, label in enumerate(hypothesis_labels)}
        for duration, ref_active, hyp_active in frames:
            for ref_label in ref_active:
                for hyp_label in hyp_active:
                    overlap[ref_index[ref_label]][hyp_index[hyp_label]] += duration
        max_overlap = max((max(row) for row in overlap), default=0.0)
        assignment = _minimum_assignment(
            [[max_overlap - value for value in row] for row in overlap]
        )
        for row, column in assignment:
            if row < len(reference_labels):
                mapping[reference_labels[row]] = (
                    hypothesis_labels[column]
                    if column < len(hypothesis_labels)
                    else None
                )

    missed = 0.0
    false_alarm = 0.0
    confusion = 0.0
    reference_time = 0.0
    scored_time = 0.0
    for duration, ref_active, hyp_active in frames:
        scored_time += duration
        reference_time += duration * len(ref_active)
        missed += duration * max(0, len(ref_active) - len(hyp_active))
        false_alarm += duration * max(0, len(hyp_active) - len(ref_active))
        correct = sum(
            1
            for ref_label in ref_active
            if mapping.get(ref_label) in hyp_active
        )
        confusion += duration * (
            min(len(ref_active), len(hyp_active)) - correct
        )
    return DerScore(
        missed_speech=missed,
        false_alarm=false_alarm,
        speaker_confusion=confusion,
        reference_speaker_time=reference_time,
        scored_time=scored_time,
        speaker_mapping=mapping,
    )


def _xml_local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _first_float(element: ET.Element, names: Sequence[str]) -> float | None:
    for name in names:
        value = element.get(name)
        if value is None:
            continue
        try:
            return float(value)
        except ValueError:
            continue
    return None


def ami_word_files(words_dir: Path, meeting_id: str) -> list[Path]:
    return sorted(words_dir.rglob(f"{meeting_id}.*.words.xml"))


def load_ami_words(words_dir: Path, meeting_id: str) -> list[TimedWord]:
    files = ami_word_files(words_dir, meeting_id)
    if not files:
        raise FileNotFoundError(
            f"No {meeting_id}.*.words.xml files found under {words_dir}"
        )
    words: list[TimedWord] = []
    prefix = f"{meeting_id}."
    suffix = ".words.xml"
    for path in files:
        name = path.name
        speaker = name[len(prefix) : -len(suffix)]
        root = ET.parse(path).getroot()
        for element in root.iter():
            if _xml_local_name(element.tag) != "w":
                continue
            start = _first_float(element, ("starttime", "start", "stime"))
            end = _first_float(element, ("endtime", "end", "etime"))
            text = "".join(element.itertext()).strip()
            if start is None or end is None or end <= start or not normalize_tokens(text):
                continue
            words.append(TimedWord(speaker, start, end, text))
    return sorted(words, key=lambda item: (item.started_at, item.ended_at, item.speaker))


def load_rttm(path: Path, recording_id: str | None = None) -> list[DiarizationSegment]:
    segments: list[DiarizationSegment] = []
    with path.open("r", encoding="utf-8") as handle:
        for line_number, raw_line in enumerate(handle, start=1):
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            fields = line.split()
            if len(fields) < 8 or fields[0].upper() != "SPEAKER":
                raise ValueError(f"Invalid RTTM line {line_number}: {line}")
            if recording_id is not None and fields[1] != recording_id:
                continue
            try:
                start = float(fields[3])
                duration = float(fields[4])
            except ValueError as exc:
                raise ValueError(f"Invalid RTTM time at line {line_number}: {line}") from exc
            if duration > 0:
                segments.append(
                    DiarizationSegment(fields[7], start, start + duration)
                )
    return sorted(segments, key=lambda item: (item.started_at, item.ended_at, item.speaker))


def rttm_recording_ids(path: Path) -> set[str]:
    recording_ids: set[str] = set()
    with path.open("r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            fields = line.split()
            if len(fields) >= 2 and fields[0].upper() == "SPEAKER":
                recording_ids.add(fields[1])
    return recording_ids


def clip_words(
    words: Sequence[TimedWord],
    *,
    clip_start: float,
    clip_duration: float,
) -> list[TimedWord]:
    clip_end = clip_start + clip_duration
    clipped: list[TimedWord] = []
    for word in words:
        midpoint = (word.started_at + word.ended_at) / 2.0
        if not clip_start <= midpoint < clip_end:
            continue
        clipped.append(
            TimedWord(
                word.speaker,
                max(0.0, word.started_at - clip_start),
                min(clip_duration, word.ended_at - clip_start),
                word.text,
            )
        )
    return clipped


def clip_segments(
    segments: Sequence[DiarizationSegment],
    *,
    clip_start: float,
    clip_duration: float,
) -> list[DiarizationSegment]:
    clip_end = clip_start + clip_duration
    return [
        DiarizationSegment(
            segment.speaker,
            max(0.0, segment.started_at - clip_start),
            min(clip_duration, segment.ended_at - clip_start),
        )
        for segment in segments
        if segment.ended_at > clip_start and segment.started_at < clip_end
    ]


def segments_from_words(
    words: Sequence[TimedWord],
    *,
    maximum_gap: float = 0.5,
) -> list[DiarizationSegment]:
    """Create a documented fallback RTTM approximation from AMI word times."""

    by_speaker: dict[str, list[TimedWord]] = {}
    for word in words:
        by_speaker.setdefault(word.speaker, []).append(word)
    segments: list[DiarizationSegment] = []
    for speaker, speaker_words in by_speaker.items():
        ordered = sorted(speaker_words, key=lambda item: item.started_at)
        if not ordered:
            continue
        start = ordered[0].started_at
        end = ordered[0].ended_at
        for word in ordered[1:]:
            if word.started_at - end <= maximum_gap:
                end = max(end, word.ended_at)
            else:
                segments.append(DiarizationSegment(speaker, start, end))
                start, end = word.started_at, word.ended_at
        segments.append(DiarizationSegment(speaker, start, end))
    return sorted(segments, key=lambda item: (item.started_at, item.ended_at, item.speaker))


def _speaker_text_from_words(words: Sequence[TimedWord]) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {}
    for word in sorted(words, key=lambda item: (item.started_at, item.ended_at)):
        grouped.setdefault(word.speaker, []).append(word.text)
    return grouped


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json_sha256(value: object) -> str:
    payload = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _timed_word_sequence_sha(transcript: object) -> str:
    return _json_sha256(
        [
            [word.started_at, word.ended_at, word.text]
            for word in getattr(transcript, "words")
        ]
    )


def _timed_word_settings(args: argparse.Namespace) -> dict[str, object]:
    return {
        "model": args.model,
        "device": args.device,
        "compute_type": args.compute_type,
        "device_index": args.device_index,
        "model_path": args.model_path,
    }


def _write_timed_word_artifact(
    path: Path,
    transcript: object,
    wav_path: Path,
    args: argparse.Namespace,
) -> tuple[str, str]:
    if path.exists():
        raise RuntimeError(f"Refusing to overwrite timed-word artifact: {path}")
    sequence_sha = _timed_word_sequence_sha(transcript)
    artifact = {
        "schema_version": 1,
        "source": {
            "wav": str(wav_path),
            "wav_sha256": _sha256(wav_path),
            "duration_seconds": float(getattr(transcript, "duration_seconds")),
        },
        "settings": _timed_word_settings(args),
        "transcript": getattr(transcript, "to_dict")(),
        "word_sequence_sha256": sequence_sha,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(
        json.dumps(artifact, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)
    return _sha256(path), sequence_sha


def _load_timed_word_artifact(
    path: Path,
    wav_path: Path,
    args: argparse.Namespace,
) -> tuple[object, str, str]:
    try:
        from .transcription import TimedWordTranscript
    except ImportError:
        from pretty_listener.transcription import TimedWordTranscript

    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        raise ValueError("Unsupported timed-word artifact schema.")
    source = value.get("source")
    if not isinstance(source, dict):
        raise ValueError("Timed-word artifact source is missing.")
    if Path(str(source.get("wav"))).expanduser().resolve() != wav_path:
        raise ValueError("Timed-word artifact belongs to another audio file.")
    if source.get("wav_sha256") != _sha256(wav_path):
        raise ValueError("Timed-word artifact audio checksum mismatch.")
    if value.get("settings") != _timed_word_settings(args):
        raise ValueError("Timed-word artifact Whisper settings mismatch.")
    transcript_value = value.get("transcript")
    if not isinstance(transcript_value, dict):
        raise ValueError("Timed-word artifact transcript is missing.")
    transcript = TimedWordTranscript.from_dict(transcript_value)
    if Path(transcript.audio_path).expanduser().resolve() != wav_path:
        raise ValueError("Timed-word transcript audio path mismatch.")
    sequence_sha = _timed_word_sequence_sha(transcript)
    if value.get("word_sequence_sha256") != sequence_sha:
        raise ValueError("Timed-word artifact sequence checksum mismatch.")
    return transcript, _sha256(path), sequence_sha


def _turn_segments(turns: Sequence[object]) -> list[DiarizationSegment]:
    segments: list[DiarizationSegment] = []
    unknown_index = 0
    for turn in turns:
        cluster_id = getattr(turn, "local_cluster_id", None)
        if cluster_id is None:
            unknown_index += 1
            label = f"unknown:{unknown_index}"
        else:
            label = f"cluster:{cluster_id}"
        segments.append(
            DiarizationSegment(
                label,
                float(getattr(turn, "started_at")),
                float(getattr(turn, "ended_at")),
            )
        )
    return segments


def _activity_segments(
    activities: Sequence[object],
    *,
    exclusive: bool,
) -> list[DiarizationSegment]:
    """Convert desktop speaker activity into benchmark-local segments."""

    segments = [
        DiarizationSegment(
            f"cluster:{int(getattr(activity, 'local_cluster_id'))}",
            float(getattr(activity, "started_at")),
            float(getattr(activity, "ended_at")),
        )
        for activity in activities
        if bool(getattr(activity, "is_exclusive")) is exclusive
        and float(getattr(activity, "ended_at"))
        > float(getattr(activity, "started_at"))
    ]
    return sorted(
        segments,
        key=lambda item: (item.started_at, item.ended_at, item.speaker),
    )


def run_desktop_pipeline(
    wav_path: Path,
    *,
    diarization_backend: str = _LEGACY_BACKEND,
    diarization_only: bool,
    model_size: str,
    device: str,
    compute_type: str,
    device_index: int,
    workers: int,
    model_path: str | None,
    timed_transcript: object | None = None,
    timed_transcript_sink: Callable[[object], tuple[str, str]] | None = None,
    timed_words_artifact_sha256: str | None = None,
    timed_word_sequence_sha256: str | None = None,
) -> dict[str, object]:
    """Run the same analysis/coalescing/storage path used by desktop media import."""

    try:
        from .media_import import analyze_media_file
        from .speaker_turns import SpeakerTurnCoalescer, split_long_turns
        from .storage import TranscriptRepository
        from .transcription import (
            TimedWordTranscript,
            TranscriptionService,
            attribute_timed_media,
            should_use_attributed_media,
            turns_to_assignment_results,
        )
    except ImportError:  # Allow `python benchmark_ami.py ...` from a source checkout.
        from pretty_listener.media_import import analyze_media_file
        from pretty_listener.speaker_turns import SpeakerTurnCoalescer, split_long_turns
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.transcription import (
            TimedWordTranscript,
            TranscriptionService,
            attribute_timed_media,
            should_use_attributed_media,
            turns_to_assignment_results,
        )

    started = time.monotonic()
    analysis = analyze_media_file(
        media_path=str(wav_path),
        relative_path=wav_path.name,
        timeline_started_at=0.0,
        timeline_offset_seconds=0.0,
        diarization_backend=diarization_backend,
    )
    actual_backend = str(analysis.diarization_backend)
    expected_backend = (
        _COMMUNITY_BACKEND_ACTUAL
        if diarization_backend == _COMMUNITY_BACKEND_REQUEST
        else _LEGACY_BACKEND
    )
    if actual_backend != expected_backend:
        raise RuntimeError(
            "Diarization backend fallback is forbidden in the benchmark: "
            f"requested {diarization_backend!r}, got {actual_backend!r}."
        )
    model_revision = analysis.diarization_model_revision
    if actual_backend == _COMMUNITY_BACKEND_ACTUAL and not model_revision:
        raise RuntimeError(
            "Community-1 benchmark result is missing its model revision."
        )
    if analysis.warnings:
        raise RuntimeError("; ".join(analysis.warnings))
    temporary_audio = Path(analysis.temporary_audio_path) if analysis.temporary_audio_path else None
    try:
        with tempfile.TemporaryDirectory(prefix="pretty-listener-ami-benchmark-") as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "benchmark.sqlite3")
            try:
                dialog_id = repository.create_dialog("AMI benchmark").id
                cluster_results = turns_to_assignment_results(analysis.turns)
                plan = repository.plan_speaker_clusters(
                    cluster_results,
                    dialog_id=dialog_id,
                    allow_short_neural_clusters=True,
                )
                assignments = dict(plan.assignments)
                provisional = set(plan.provisional_cluster_ids)

                vectors_by_key: dict[tuple[float, ...], list[float]] = {}
                for turn in analysis.turns:
                    vector = turn.clustering_voiceprint or turn.speaker_voiceprint
                    if vector is not None:
                        key = tuple(round(value, 6) for value in vector)
                        vectors_by_key.setdefault(key, vector)
                keys = list(vectors_by_key)
                score_rows = repository.score_voiceprints_against_speakers(
                    [vectors_by_key[key] for key in keys],
                    dialog_id=dialog_id,
                )
                score_cache = dict(zip(keys, score_rows))

                def profile_scores(vector: list[float]) -> list[tuple[int, float, bool]]:
                    return score_cache.get(tuple(round(value, 6) for value in vector), [])

                if actual_backend == _COMMUNITY_BACKEND_ACTUAL:
                    # Community-1 exclusive speaker boundaries are authoritative.
                    # The legacy coalescer is allowed to absorb a short turn into a
                    # different neighbouring cluster, which would corrupt pyannote's
                    # output and make this benchmark differ from the desktop path.
                    turns = split_long_turns(analysis.turns)
                    diarization_segments = _activity_segments(
                        analysis.speaker_activities,
                        exclusive=False,
                    )
                    exclusive_diarization_segments = _activity_segments(
                        analysis.speaker_activities,
                        exclusive=True,
                    )
                    # Count Community speakers from the overlap-aware regular
                    # timeline, not from exclusive turns.  A speaker who only
                    # occurs during overlap is still a detected raw cluster even
                    # when no exclusive turn (and therefore no attributed word)
                    # exists for that cluster.
                    detected_cluster_ids = {
                        int(activity.local_cluster_id)
                        for activity in analysis.speaker_activities
                        if not bool(activity.is_exclusive)
                        and float(activity.ended_at) > float(activity.started_at)
                    }
                    if analysis.turns and (
                        not diarization_segments
                        or not exclusive_diarization_segments
                    ):
                        raise RuntimeError(
                            "Community-1 benchmark requires both regular and "
                            "exclusive speaker timelines."
                        )
                else:
                    turns = split_long_turns(
                        SpeakerTurnCoalescer().coalesce(
                            analysis.turns,
                            cluster_assignments=assignments,
                            speaker_profile_scores=profile_scores,
                        )
                    )
                    diarization_segments = _turn_segments(turns)
                    # Legacy diarization has no distinct overlap-aware output.
                    # Keep its historical planned-turn timeline for both fields.
                    exclusive_diarization_segments = list(diarization_segments)
                    detected_cluster_ids = {
                        int(turn.local_cluster_id)
                        for turn in turns
                        if turn.local_cluster_id is not None
                    }
                job_id = "ami-benchmark"
                repository.record_media_diarization(
                    dialog_id=dialog_id,
                    job_id=job_id,
                    media_path=str(wav_path),
                    relative_path=wav_path.name,
                    duration_seconds=analysis.duration_seconds,
                    backend=actual_backend,
                    model_revision=model_revision,
                    activities=analysis.speaker_activities,
                    assignments=assignments,
                )
                common: dict[str, object] = {
                    "duration_seconds": analysis.duration_seconds,
                    "diarization_backend": actual_backend,
                    "diarization_model_revision": model_revision,
                    "analysis_turn_count": len(analysis.turns),
                    "transcription_turn_count": len(turns),
                    "detected_cluster_count": len(detected_cluster_ids),
                    "diarization_segments": [asdict(item) for item in diarization_segments],
                    "exclusive_diarization_segments": [
                        asdict(item) for item in exclusive_diarization_segments
                    ],
                    "warnings": analysis.warnings,
                    "speaker_assignment_policy_revision": (
                        SPEAKER_ASSIGNMENT_POLICY_REVISION
                    ),
                }
                if diarization_only:
                    common.update(
                        {
                            "utterances": [],
                            "elapsed_seconds": time.monotonic() - started,
                        }
                    )
                    return common

                results = []
                service = TranscriptionService(
                    model_size=model_size,
                    device=device,
                    compute_type=compute_type,
                    device_index=device_index,
                    max_workers=max(1, workers),
                    model_path=model_path,
                )
                try:
                    if timed_transcript is not None or timed_transcript_sink is not None:
                        if not turns:
                            raise RuntimeError(
                                "Paired timed-word benchmark requires diarization turns."
                            )
                        transcript = timed_transcript
                        if transcript is None:
                            transcript = service.submit_timed_media_decode(
                                str(wav_path.resolve()),
                                analysis.duration_seconds,
                            ).result()
                            if timed_transcript_sink is None:
                                raise RuntimeError("Missing timed-word artifact sink.")
                            (
                                timed_words_artifact_sha256,
                                timed_word_sequence_sha256,
                            ) = timed_transcript_sink(transcript)
                        if not isinstance(transcript, TimedWordTranscript):
                            raise RuntimeError("Invalid timed-word transcript artifact.")
                        # Both analyses create backend-specific temporary WAVs.
                        # The frozen source WAV is checksum-verified by the harness,
                        # so bind both timelines to that stable artifact identity.
                        stable_turns = [
                            replace(turn, audio_path=transcript.audio_path)
                            for turn in turns
                        ]
                        results = attribute_timed_media(stable_turns, transcript)
                        transcription_mode = "shared_timed_words"
                    elif should_use_attributed_media(turns, analysis.duration_seconds):
                        results = service.submit_attributed_media(
                            turns,
                            dialog_id=dialog_id,
                            job_id=job_id,
                            label=wav_path.name,
                            duration_seconds=analysis.duration_seconds,
                        ).result()
                        transcription_mode = "attributed_file"
                    else:
                        submitted = [
                            (
                                index,
                                service.submit_turn(
                                    turn,
                                    dialog_id=dialog_id,
                                    job_id=job_id,
                                    turn_index=index,
                                    total_turns=len(turns),
                                    file_index=1,
                                    label=wav_path.name,
                                ),
                            )
                            for index, turn in enumerate(turns, start=1)
                        ]
                        results = [
                            future.result()
                            for _, future in sorted(
                                submitted,
                                key=lambda item: item[0],
                            )
                        ]
                        transcription_mode = "turns"
                finally:
                    service.stop(wait=True)

                cluster_utterance_ids: dict[int, list[int]] = {}
                for result in results:
                    if not result.text.strip():
                        continue
                    speaker_id = None
                    cluster_id = result.local_cluster_id
                    if cluster_id is not None:
                        speaker_id = assignments.get(cluster_id)
                        if speaker_id is None and cluster_id in provisional:
                            speaker_id = repository.create_speaker()
                            assignments[cluster_id] = speaker_id
                            provisional.discard(cluster_id)
                        repository.assign_recording_speaker(
                            job_id,
                            cluster_id,
                            speaker_id,
                        )
                    utterance = repository.insert_assigned_result(
                        replace(result, assigned_speaker_id=speaker_id),
                        dialog_id,
                        speaker_id=speaker_id,
                        run_repairs=False,
                    )
                    if cluster_id is not None:
                        cluster_utterance_ids.setdefault(cluster_id, []).append(
                            utterance.id
                        )
                repository.finalize_dialog_speakers(dialog_id)
                utterances = repository.list_utterances(dialog_id)
                utterance_by_id = {item.id: item for item in utterances}
                cluster_to_final_speaker: dict[str, str | None] = {}
                cluster_assignment_conflicts: list[dict[str, object]] = []
                for cluster_id, utterance_ids in sorted(cluster_utterance_ids.items()):
                    labels = sorted(
                        {
                            (
                                f"speaker:{item.speaker_id}"
                                if item.speaker_id is not None
                                else "unknown"
                            )
                            for utterance_id in utterance_ids
                            for item in [utterance_by_id[utterance_id]]
                        }
                    )
                    resolved = (
                        labels[0]
                        if len(labels) == 1 and labels[0] != "unknown"
                        else None
                    )
                    cluster_to_final_speaker[str(cluster_id)] = resolved
                    if len(labels) != 1:
                        cluster_assignment_conflicts.append(
                            {
                                "local_cluster_id": cluster_id,
                                "final_speakers": labels,
                            }
                        )
                clusters_by_final_speaker: dict[str, list[int]] = {}
                for raw_cluster_id, speaker_label in cluster_to_final_speaker.items():
                    if speaker_label is not None:
                        clusters_by_final_speaker.setdefault(
                            speaker_label, []
                        ).append(int(raw_cluster_id))
                authoritative_cluster_collapses = [
                    {
                        "speaker": speaker_label,
                        "local_cluster_ids": sorted(cluster_ids),
                    }
                    for speaker_label, cluster_ids in sorted(
                        clusters_by_final_speaker.items()
                    )
                    if len(cluster_ids) > 1
                ]
                unassigned_attributed_clusters = sorted(
                    int(cluster_id)
                    for cluster_id, speaker_label in cluster_to_final_speaker.items()
                    if speaker_label is None
                )
                final_speaker_stream_count = len(
                    {
                        (
                            f"speaker:{item.speaker_id}"
                            if item.speaker_id is not None
                            else "unknown"
                        )
                        for item in utterances
                    }
                )
                if actual_backend == _COMMUNITY_BACKEND_ACTUAL and (
                    authoritative_cluster_collapses
                    or unassigned_attributed_clusters
                    or cluster_assignment_conflicts
                ):
                    raise RuntimeError(
                        "Community authoritative cluster assignment is not "
                        "injective after speaker finalization: "
                        f"collapses={authoritative_cluster_collapses}, "
                        f"unassigned={unassigned_attributed_clusters}, "
                        f"conflicts={cluster_assignment_conflicts}."
                    )
                common.update(
                    {
                        "utterances": [
                            {
                                "started_at": item.started_at,
                                "ended_at": item.ended_at,
                                "speaker": (
                                    f"speaker:{item.speaker_id}"
                                    if item.speaker_id is not None
                                    else "unknown"
                                ),
                                "speaker_display_name": item.speaker_display_name,
                                "text": item.text,
                                "language": item.language,
                                "language_probability": item.language_probability,
                            }
                            for item in utterances
                        ],
                        "transcription_mode": transcription_mode,
                        "timed_words_artifact_sha256": timed_words_artifact_sha256,
                        "timed_word_sequence_sha256": timed_word_sequence_sha256,
                        "timed_word_count": (
                            len(transcript.words)
                            if timed_transcript is not None
                            or timed_transcript_sink is not None
                            else None
                        ),
                        "attributed_local_cluster_count": len(
                            cluster_to_final_speaker
                        ),
                        "final_speaker_stream_count": final_speaker_stream_count,
                        "cluster_to_final_speaker": cluster_to_final_speaker,
                        "authoritative_cluster_collapses": (
                            authoritative_cluster_collapses
                        ),
                        "unassigned_attributed_local_clusters": (
                            unassigned_attributed_clusters
                        ),
                        "cluster_assignment_conflicts": (
                            cluster_assignment_conflicts
                        ),
                        "elapsed_seconds": time.monotonic() - started,
                    }
                )
                return common
            finally:
                repository.close()
    finally:
        if temporary_audio is not None:
            temporary_audio.unlink(missing_ok=True)


def _infer_meeting_id(
    wav_path: Path,
    words_dir: Path | None,
    rttm_path: Path | None,
) -> str:
    stem_match = re.search(r"[A-Za-z]{2}\d{4}[a-z]?", wav_path.stem)
    if stem_match:
        return stem_match.group(0)
    if words_dir is not None:
        meetings = {
            path.name.rsplit(".", 3)[0]
            for path in words_dir.rglob("*.words.xml")
            if path.name.count(".") >= 3
        }
        if len(meetings) == 1:
            return meetings.pop()
    if rttm_path is not None:
        recordings = {
            line.split()[1]
            for line in rttm_path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#") and len(line.split()) >= 2
        }
        if len(recordings) == 1:
            return recordings.pop()
    raise ValueError("Cannot infer meeting id; pass --meeting-id explicitly.")


def run_benchmark(args: argparse.Namespace) -> dict[str, object]:
    wav_path = Path(args.wav).expanduser().resolve()
    words_dir = (
        Path(args.ami_words_dir).expanduser().resolve()
        if args.ami_words_dir
        else None
    )
    rttm_path = Path(args.rttm).expanduser().resolve() if args.rttm else None
    if not wav_path.is_file():
        raise FileNotFoundError(wav_path)
    if not args.diarization_only and words_dir is None:
        raise ValueError("--ami-words-dir is required unless --diarization-only is used.")
    if words_dir is None and rttm_path is None:
        raise ValueError("Provide --ami-words-dir or --rttm reference annotations.")
    timed_words_in = getattr(args, "timed_words_in", None)
    timed_words_out = getattr(args, "timed_words_out", None)
    if timed_words_in and timed_words_out:
        raise ValueError("Use only one of --timed-words-in/--timed-words-out.")
    if args.diarization_only and (timed_words_in or timed_words_out):
        raise ValueError("Timed-word artifacts require transcription scoring.")
    meeting_id = args.meeting_id or _infer_meeting_id(wav_path, words_dir, rttm_path)

    timed_transcript: object | None = None
    artifact_sha: str | None = None
    sequence_sha: str | None = None
    if timed_words_in:
        artifact_path = Path(timed_words_in).expanduser().resolve()
        timed_transcript, artifact_sha, sequence_sha = _load_timed_word_artifact(
            artifact_path, wav_path, args
        )
    artifact_output = (
        Path(timed_words_out).expanduser().resolve() if timed_words_out else None
    )

    def persist_transcript(transcript: object) -> tuple[str, str]:
        if artifact_output is None:
            raise RuntimeError("Missing timed-word artifact output path.")
        return _write_timed_word_artifact(
            artifact_output, transcript, wav_path, args
        )

    requested_backend = getattr(
        args,
        "diarization_backend",
        _LEGACY_BACKEND,
    )
    pipeline = run_desktop_pipeline(
        wav_path,
        diarization_backend=requested_backend,
        diarization_only=args.diarization_only,
        model_size=args.model,
        device=args.device,
        compute_type=args.compute_type,
        device_index=args.device_index,
        workers=args.workers,
        model_path=args.model_path,
        timed_transcript=timed_transcript,
        timed_transcript_sink=(persist_transcript if artifact_output else None),
        timed_words_artifact_sha256=artifact_sha,
        timed_word_sequence_sha256=sequence_sha,
    )
    actual_backend = str(
        pipeline.get("diarization_backend", _LEGACY_BACKEND)
    )
    expected_backend = (
        _COMMUNITY_BACKEND_ACTUAL
        if requested_backend == _COMMUNITY_BACKEND_REQUEST
        else _LEGACY_BACKEND
    )
    if actual_backend != expected_backend:
        raise RuntimeError(
            "Diarization backend fallback is forbidden in the benchmark: "
            f"requested {requested_backend!r}, got {actual_backend!r}."
        )
    model_revision = pipeline.get("diarization_model_revision")
    if actual_backend == _COMMUNITY_BACKEND_ACTUAL and not model_revision:
        raise RuntimeError(
            "Community-1 benchmark result is missing its model revision."
        )
    duration = float(pipeline["duration_seconds"])
    words = (
        clip_words(
            load_ami_words(words_dir, meeting_id),
            clip_start=args.reference_offset,
            clip_duration=duration,
        )
        if words_dir is not None
        else []
    )
    if rttm_path is not None:
        recording_ids = rttm_recording_ids(rttm_path)
        rttm_recording_id = args.rttm_recording_id or meeting_id
        if rttm_recording_id not in recording_ids and len(recording_ids) == 1:
            rttm_recording_id = next(iter(recording_ids))
        raw_rttm_segments = load_rttm(rttm_path, rttm_recording_id)
        if not raw_rttm_segments:
            available = ", ".join(sorted(recording_ids)) or "none"
            raise ValueError(
                f"No RTTM segments for recording {rttm_recording_id!r}; "
                f"available ids: {available}"
            )
        rttm_offset = args.rttm_offset
        if rttm_offset is None:
            rttm_offset = (
                0.0
                if max(item.ended_at for item in raw_rttm_segments) <= duration + 1.0
                else args.reference_offset
            )
        reference_segments = clip_segments(
            raw_rttm_segments,
            clip_start=rttm_offset,
            clip_duration=duration,
        )
        diarization_reference = "rttm"
    else:
        rttm_recording_id = None
        rttm_offset = None
        reference_segments = segments_from_words(words)
        diarization_reference = "word_times_fallback"

    hypothesis_segments = [
        DiarizationSegment(**item)
        for item in pipeline["diarization_segments"]  # type: ignore[union-attr]
    ]
    exclusive_hypothesis_segments = [
        DiarizationSegment(**item)
        for item in pipeline.get(  # type: ignore[union-attr]
            "exclusive_diarization_segments",
            pipeline["diarization_segments"],  # type: ignore[index]
        )
    ]
    metrics: dict[str, object] = {
        "diarization": diarization_error_rate(
            reference_segments,
            hypothesis_segments,
            collar=args.collar,
            ignore_overlap=not args.score_overlap,
            evaluation_start=0.0,
            evaluation_end=duration,
        ).to_dict(),
        "exclusive_diarization": diarization_error_rate(
            reference_segments,
            exclusive_hypothesis_segments,
            collar=args.collar,
            ignore_overlap=not args.score_overlap,
            evaluation_start=0.0,
            evaluation_end=duration,
        ).to_dict(),
    }
    utterances = pipeline["utterances"]
    if not args.diarization_only:
        reference_text = " ".join(word.text for word in words)
        hypothesis_text = " ".join(item["text"] for item in utterances)  # type: ignore[index,union-attr]
        hypothesis_by_speaker: dict[str, list[str]] = {}
        for item in utterances:  # type: ignore[union-attr]
            hypothesis_by_speaker.setdefault(item["speaker"], []).append(item["text"])
        reference_by_speaker = _speaker_text_from_words(words)
        metrics.update(
            {
                "wer": word_error_rate(reference_text, hypothesis_text).to_dict(),
                "wer_without_fillers": word_error_rate(
                    reference_text,
                    hypothesis_text,
                    drop_fillers=True,
                ).to_dict(),
                "cpwer": concatenated_permutation_wer(
                    reference_by_speaker,
                    hypothesis_by_speaker,
                ).to_dict(),
            }
        )
        ui_segments = [
            DiarizationSegment(
                item["speaker"],
                float(item["started_at"]),
                float(item["ended_at"]),
            )
            for item in utterances  # type: ignore[union-attr]
        ]
        metrics["ui_diarization"] = diarization_error_rate(
            reference_segments,
            ui_segments,
            collar=args.collar,
            ignore_overlap=not args.score_overlap,
            evaluation_start=0.0,
            evaluation_end=duration,
        ).to_dict()

    word_files = ami_word_files(words_dir, meeting_id) if words_dir is not None else []
    return {
        "schema_version": 1,
        "meeting_id": meeting_id,
        "inputs": {
            "wav": str(wav_path),
            "wav_sha256": _sha256(wav_path),
            "ami_word_files": {
                str(path): _sha256(path) for path in word_files
            },
            "rttm": str(rttm_path) if rttm_path is not None else None,
            "rttm_sha256": _sha256(rttm_path) if rttm_path is not None else None,
            "rttm_recording_id": rttm_recording_id,
            "rttm_offset_seconds": rttm_offset,
            "reference_offset_seconds": args.reference_offset,
            "diarization_reference": diarization_reference,
        },
        "settings": {
            "diarization_only": args.diarization_only,
            "diarization_backend_requested": requested_backend,
            "diarization_backend_actual": actual_backend,
            "diarization_model_revision": model_revision,
            "model": args.model,
            "device": args.device,
            "compute_type": args.compute_type,
            "device_index": args.device_index,
            "workers": args.workers,
            "model_path": args.model_path,
            "der_collar_seconds": args.collar,
            "der_ignore_overlap": not args.score_overlap,
        },
        "reference": {
            "word_count": sum(len(normalize_tokens(word.text)) for word in words),
            "timed_word_count": len(words),
            "speaker_count": len({word.speaker for word in words}),
            "diarization_segment_count": len(reference_segments),
        },
        "pipeline": pipeline,
        "metrics": metrics,
    }


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Reproducible AMI benchmark for the Pretty Listener desktop pipeline."
    )
    parser.add_argument("--wav", required=True, help="WAV/media file to process")
    parser.add_argument(
        "--ami-words-dir",
        help="Directory containing AMI <meeting>.<speaker>.words.xml files",
    )
    parser.add_argument("--rttm", help="Optional reference RTTM for DER")
    parser.add_argument(
        "--rttm-recording-id",
        help="Recording id inside RTTM (auto-selected when the file has one id)",
    )
    parser.add_argument(
        "--rttm-offset",
        type=float,
        help=(
            "RTTM time corresponding to input second zero; auto-detects "
            "clip-relative RTTM when omitted"
        ),
    )
    parser.add_argument("--meeting-id", help="AMI/RTTM recording id (for example ES2002a)")
    parser.add_argument(
        "--reference-offset",
        type=float,
        default=0.0,
        help="Absolute meeting time corresponding to second zero of the input",
    )
    parser.add_argument(
        "--diarization-only",
        action="store_true",
        help="Skip Whisper and SQLite utterance transcription",
    )
    parser.add_argument(
        "--diarization-backend",
        choices=(_LEGACY_BACKEND, _COMMUNITY_BACKEND_REQUEST),
        default=_LEGACY_BACKEND,
        help=(
            "Desktop diarization backend. Community mode must complete with "
            "pyannote Community-1; benchmark fallback is forbidden."
        ),
    )
    parser.add_argument("--model", default="small")
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--compute-type", default="int8")
    parser.add_argument("--device-index", type=int, default=0)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--model-path")
    timed_words = parser.add_mutually_exclusive_group()
    timed_words.add_argument(
        "--timed-words-in",
        help="Reuse a checksum-pinned speaker-neutral Whisper word artifact",
    )
    timed_words.add_argument(
        "--timed-words-out",
        help="Decode Whisper once and atomically persist its timed-word artifact",
    )
    parser.add_argument("--collar", type=float, default=0.25)
    parser.add_argument(
        "--score-overlap",
        action="store_true",
        help="Include reference overlap in DER (default: ignore it)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print the complete result as JSON instead of a short summary",
    )
    parser.add_argument("--json-out", help="Also write the complete result to this path")
    return parser


def _format_rate(value: object) -> str:
    return "n/a" if value is None else f"{100.0 * float(value):.2f}%"


def _print_summary(result: Mapping[str, object]) -> None:
    pipeline = result["pipeline"]
    metrics = result["metrics"]
    print(
        f"{result['meeting_id']}: "
        f"{pipeline['transcription_turn_count']} turns, "  # type: ignore[index]
        f"{pipeline['detected_cluster_count']} clusters"  # type: ignore[index]
    )
    if "wer" in metrics:  # type: ignore[operator]
        print(f"WER:   {_format_rate(metrics['wer']['error_rate'])}")  # type: ignore[index]
        print(f"cpWER: {_format_rate(metrics['cpwer']['error_rate'])}")  # type: ignore[index]
    print(f"DER:   {_format_rate(metrics['diarization']['error_rate'])}")  # type: ignore[index]
    if "ui_diarization" in metrics:  # type: ignore[operator]
        print(f"UI DER:{_format_rate(metrics['ui_diarization']['error_rate'])}")  # type: ignore[index]


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_argument_parser()
    args = parser.parse_args(argv)
    try:
        result = run_benchmark(args)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        parser.error(str(exc))
    serialized = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True)
    if args.json_out:
        output_path = Path(args.json_out).expanduser().resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(serialized + "\n", encoding="utf-8")
    if args.json:
        print(serialized)
    else:
        _print_summary(result)
        if args.json_out:
            print(f"JSON:  {Path(args.json_out).expanduser().resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
