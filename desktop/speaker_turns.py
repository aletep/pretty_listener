from __future__ import annotations

from dataclasses import dataclass, replace
import math
from typing import Callable

from .config import FRAME_MS, SAMPLE_WIDTH_BYTES
from .diagnostics import get_logger
from .models import SpeakerTurn
from .neural_voiceprint import extract_neural_voiceprint, extract_neural_voiceprints
from .segmentation import (
    SileroStreamingVad,
    SpeechDetector,
    WebRtcSpeechDetector,
    normalized_pcm_rms,
)
from .voiceprint import (
    VOICEPRINT_MATCH_MARGIN,
    VOICEPRINT_SIMILARITY_THRESHOLD,
    cosine_similarity,
    extract_voiceprint,
)

VoiceprintExtractor = Callable[[bytes, int, int], list[float] | None]
SpeechRegionFinder = Callable[[bytes, int, int], list[tuple[float, float]]]
SpeakerTurnProgress = Callable[[str, int, int | None, str | None], None]
SpeakerScore = tuple[int, float, bool]
SpeakerScoreProvider = Callable[[list[float]], list[SpeakerScore]]

logger = get_logger()

SPEAKER_WINDOW_SECONDS = 1.5
SPEAKER_WINDOW_STEP_SECONDS = 0.5
SPEAKER_CLUSTER_THRESHOLD = 0.72
# Window clustering and recording-wide identity clustering solve different
# problems.  The strict window threshold keeps local speaker-change boundaries,
# while the lower recording-wide threshold joins fragmented WeSpeaker turns
# emitted by our local NumPy fbank pipeline.
SPEAKER_RECLUSTER_THRESHOLD = 0.28
LEGACY_SPEAKER_CLUSTER_THRESHOLD = 0.90
SPEAKER_CHANGE_DEBOUNCE_WINDOWS = 2
MIN_SPEAKER_TURN_SECONDS = 0.8
CONFIDENT_VOICEPRINT_SECONDS = 1.8
CONFIDENT_VOICEPRINT_WINDOWS = 2
WEAK_TURN_SECONDS = 2.5
SPEAKER_CHANGE_CONFIRM_SECONDS = 1.2
SHORT_CONTINUITY_SIMILARITY = 0.88
MAX_UNCERTAIN_CONTINUITY_SECONDS = 1.2
SPEECH_REGION_START_MS = 150
MEDIA_SPEECH_REGION_START_MS = 90
MEDIA_SILERO_SPEECH_THRESHOLD = 0.35
MEDIA_SILERO_SILENCE_THRESHOLD = 0.15
SPEECH_REGION_END_MS = 300
SPEECH_REGION_PADDING_MS = 150
SPEECH_REGION_MERGE_GAP_MS = 250
MIN_SPEECH_REGION_SECONDS = 0.25
MAX_TRANSCRIPTION_TURN_SECONDS = 30.0
STRONG_DIFFERENT_SPEAKER_THRESHOLD = VOICEPRINT_SIMILARITY_THRESHOLD
STRONG_DIFFERENT_SPEAKER_MARGIN = VOICEPRINT_MATCH_MARGIN


@dataclass(frozen=True)
class VoiceWindow:
    started_at: float
    ended_at: float
    vector: list[float]
    cluster_id: int


@dataclass
class _Cluster:
    id: int
    centroid: list[float]
    count: int = 1


class SpeakerTurnAnalyzer:
    def __init__(
        self,
        voiceprint_extractor: VoiceprintExtractor = extract_voiceprint,
        clustering_voiceprint_extractor: VoiceprintExtractor | None = None,
        speech_region_finder: SpeechRegionFinder | None = None,
        window_seconds: float = SPEAKER_WINDOW_SECONDS,
        step_seconds: float = SPEAKER_WINDOW_STEP_SECONDS,
        cluster_threshold: float = SPEAKER_CLUSTER_THRESHOLD,
        recluster_threshold: float = SPEAKER_RECLUSTER_THRESHOLD,
        change_debounce_windows: int = SPEAKER_CHANGE_DEBOUNCE_WINDOWS,
        min_turn_seconds: float = MIN_SPEAKER_TURN_SECONDS,
        change_confirm_seconds: float = SPEAKER_CHANGE_CONFIRM_SECONDS,
    ) -> None:
        self.voiceprint_extractor = voiceprint_extractor
        self._uses_default_neural_clustering = False
        if clustering_voiceprint_extractor is not None:
            self.clustering_voiceprint_extractor = clustering_voiceprint_extractor
        elif voiceprint_extractor is extract_voiceprint:
            self.clustering_voiceprint_extractor = self._neural_or_fallback_voiceprint
            self._uses_default_neural_clustering = True
        else:
            self.clustering_voiceprint_extractor = voiceprint_extractor
        self.speech_region_finder = speech_region_finder or find_speech_regions
        self.window_seconds = window_seconds
        self.step_seconds = step_seconds
        self.cluster_threshold = cluster_threshold
        self.recluster_threshold = recluster_threshold
        self.change_debounce_windows = max(1, change_debounce_windows)
        self.min_turn_seconds = min_turn_seconds
        self.change_confirm_seconds = change_confirm_seconds

    def analyze(
        self,
        pcm_bytes: bytes,
        sample_rate: int,
        source: str,
        started_at: float,
        device_name: str | None = None,
        progress_callback: SpeakerTurnProgress | None = None,
    ) -> list[SpeakerTurn]:
        if not pcm_bytes:
            return []
        if source != "remote":
            _emit_progress(progress_callback, "turn_cutting", 1, 1, "self")
            duration = _duration_seconds(pcm_bytes, sample_rate)
            return [
                SpeakerTurn(
                    source="self",
                    device_name=device_name,
                    started_at=started_at,
                    ended_at=started_at + duration,
                    sample_rate=sample_rate,
                    pcm_bytes=pcm_bytes,
                    speech_duration=duration,
                )
            ]

        _emit_progress(progress_callback, "speech_scan", 0, 1, None)
        regions = self.speech_region_finder(pcm_bytes, sample_rate, SAMPLE_WIDTH_BYTES)
        _emit_progress(
            progress_callback,
            "speech_scan",
            1,
            1,
            f"{len(regions)} speech regions",
        )
        total_windows = sum(
            self._voice_window_count(max(0.0, region_start), max(region_start, region_end))
            for region_start, region_end in regions
        )
        completed_windows = 0
        _emit_progress(progress_callback, "voiceprint_windows", 0, total_windows, None)

        def on_window_processed() -> None:
            nonlocal completed_windows
            completed_windows += 1
            _emit_progress(
                progress_callback,
                "voiceprint_windows",
                completed_windows,
                total_windows,
                None,
            )

        turns: list[SpeakerTurn] = []
        clusters: list[_Cluster] = []
        for region_start, region_end in regions:
            turns.extend(
                self._analyze_region(
                    pcm_bytes=pcm_bytes,
                    sample_rate=sample_rate,
                    started_at=started_at,
                    device_name=device_name,
                    region_start=max(0.0, region_start),
                    region_end=max(region_start, region_end),
                    clusters=clusters,
                    window_processed=on_window_processed,
                )
            )

        reclustered_turns = self._recluster_turns(turns)
        merged_turns = self._merge_short_turns(reclustered_turns)
        _emit_progress(
            progress_callback,
            "turn_cutting",
            len(merged_turns),
            max(1, len(merged_turns)),
            f"{len(merged_turns)} turns",
        )
        return merged_turns

    def _recluster_turns(self, turns: list[SpeakerTurn]) -> list[SpeakerTurn]:
        vector_indexes = [
            index
            for index, turn in enumerate(turns)
            if (turn.clustering_voiceprint or turn.speaker_voiceprint) is not None
        ]
        if len(vector_indexes) <= 1:
            return turns
        vectors = [
            turns[index].clustering_voiceprint or turns[index].speaker_voiceprint
            for index in vector_indexes
        ]
        concrete_vectors = [vector for vector in vectors if vector is not None]
        threshold = (
            self.recluster_threshold
            if concrete_vectors and all(len(vector) == 256 for vector in concrete_vectors)
            else max(self.recluster_threshold, LEGACY_SPEAKER_CLUSTER_THRESHOLD)
        )
        cluster_ids = _iterative_cluster_vectors(concrete_vectors, threshold)
        rebuilt = list(turns)
        for turn_index, cluster_id in zip(vector_indexes, cluster_ids):
            rebuilt[turn_index] = _replace_turn_cluster(rebuilt[turn_index], cluster_id)
        return rebuilt

    def _neural_or_fallback_voiceprint(
        self,
        pcm_bytes: bytes,
        sample_rate: int,
        sample_width_bytes: int,
    ) -> list[float] | None:
        return extract_neural_voiceprint(
            pcm_bytes,
            sample_rate,
            sample_width_bytes,
        ) or self.voiceprint_extractor(
            pcm_bytes,
            sample_rate,
            sample_width_bytes,
        )

    def _analyze_region(
        self,
        pcm_bytes: bytes,
        sample_rate: int,
        started_at: float,
        device_name: str | None,
        region_start: float,
        region_end: float,
        clusters: list[_Cluster],
        window_processed: Callable[[], None] | None = None,
    ) -> list[SpeakerTurn]:
        if region_end - region_start <= 0:
            return []
        windows = self._voice_windows(
            pcm_bytes,
            sample_rate,
            region_start,
            region_end,
            clusters=clusters,
            window_processed=window_processed,
        )
        if not windows:
            vector = self._expanded_region_voiceprint(
                pcm_bytes,
                sample_rate,
                region_start,
                region_end,
            )
            cluster_id = self._assign_cluster(clusters, vector) if vector else None
            return [
                self._make_turn(
                    pcm_bytes,
                    sample_rate,
                    started_at,
                    device_name,
                    region_start,
                    region_end,
                    cluster_id,
                    vector,
                    1 if vector is not None else 0,
                    None,
                )
            ]

        turns: list[SpeakerTurn] = []
        for turn_start, turn_end, cluster_id in self._turn_boundaries(
            windows,
            region_start,
            region_end,
        ):
            if turn_end <= turn_start:
                continue
            vector, window_count = self._turn_voiceprint(
                windows,
                cluster_id,
                turn_start,
                turn_end,
            )
            turns.append(
                self._make_turn(
                    pcm_bytes,
                    sample_rate,
                    started_at,
                    device_name,
                    turn_start,
                    turn_end,
                    cluster_id,
                    vector,
                    window_count,
                    None,
                )
            )
        return turns

    def _voice_windows(
        self,
        pcm_bytes: bytes,
        sample_rate: int,
        region_start: float,
        region_end: float,
        clusters: list[_Cluster],
        window_processed: Callable[[], None] | None = None,
    ) -> list[VoiceWindow]:
        region_duration = region_end - region_start
        if region_duration <= 0:
            return []

        if region_duration < self.window_seconds:
            starts = [region_start]
            window_seconds = region_duration
        else:
            starts = []
            cursor = region_start
            while cursor + self.window_seconds <= region_end + 1e-9:
                starts.append(cursor)
                cursor += self.step_seconds
            if starts and starts[-1] + self.window_seconds < region_end:
                starts.append(max(region_start, region_end - self.window_seconds))
            window_seconds = self.window_seconds

        window_items: list[tuple[float, float, bytes]] = []
        for window_start in starts:
            window_end = min(region_end, window_start + window_seconds)
            if window_end - window_start < self.min_turn_seconds:
                continue
            window_pcm = slice_pcm(pcm_bytes, sample_rate, window_start, window_end)
            window_items.append((window_start, window_end, window_pcm))

        if self._uses_default_neural_clustering:
            vectors = extract_neural_voiceprints(
                [item[2] for item in window_items],
                sample_rate,
                SAMPLE_WIDTH_BYTES,
            )
        else:
            vectors = [
                self.clustering_voiceprint_extractor(
                    item[2],
                    sample_rate,
                    SAMPLE_WIDTH_BYTES,
                )
                for item in window_items
            ]

        windows: list[VoiceWindow] = []
        for (window_start, window_end, window_pcm), vector in zip(
            window_items,
            vectors,
        ):
            if window_processed is not None:
                window_processed()
            used_legacy_fallback = False
            if vector is None and self._uses_default_neural_clustering:
                vector = self.voiceprint_extractor(
                    window_pcm,
                    sample_rate,
                    SAMPLE_WIDTH_BYTES,
                )
                used_legacy_fallback = vector is not None
            if vector is None:
                continue
            cluster_id = self._assign_cluster(
                clusters,
                vector,
                threshold=(
                    LEGACY_SPEAKER_CLUSTER_THRESHOLD
                    if used_legacy_fallback
                    else self.cluster_threshold
                ),
            )
            windows.append(VoiceWindow(window_start, window_end, vector, cluster_id))
        return windows

    def _expanded_region_voiceprint(
        self,
        pcm_bytes: bytes,
        sample_rate: int,
        region_start: float,
        region_end: float,
    ) -> list[float] | None:
        duration = _duration_seconds(pcm_bytes, sample_rate)
        if duration <= 0 or region_end <= region_start:
            return None
        target_duration = max(self.window_seconds, self.min_turn_seconds)
        midpoint = (region_start + region_end) / 2.0
        expanded_start = max(0.0, midpoint - target_duration / 2.0)
        expanded_end = min(duration, expanded_start + target_duration)
        expanded_start = max(0.0, expanded_end - target_duration)
        if expanded_end - expanded_start < self.min_turn_seconds:
            return None
        expanded_pcm = slice_pcm(pcm_bytes, sample_rate, expanded_start, expanded_end)
        return self.clustering_voiceprint_extractor(
            expanded_pcm,
            sample_rate,
            SAMPLE_WIDTH_BYTES,
        )

    def _voice_window_count(self, region_start: float, region_end: float) -> int:
        region_duration = region_end - region_start
        if region_duration <= 0:
            return 0
        if region_duration < self.window_seconds:
            return 1 if region_duration >= self.min_turn_seconds else 0
        count = 0
        cursor = region_start
        last_start: float | None = None
        while cursor + self.window_seconds <= region_end + 1e-9:
            count += 1
            last_start = cursor
            cursor += self.step_seconds
        if last_start is not None and last_start + self.window_seconds < region_end:
            count += 1
        return count

    def _assign_cluster(
        self,
        clusters: list[_Cluster],
        vector: list[float],
        threshold: float | None = None,
    ) -> int:
        best_cluster: _Cluster | None = None
        best_score = -1.0
        for cluster in clusters:
            score = cosine_similarity(vector, cluster.centroid)
            if score > best_score:
                best_score = score
                best_cluster = cluster
        effective_threshold = self.cluster_threshold if threshold is None else threshold
        if best_cluster is None or best_score < effective_threshold:
            cluster_id = len(clusters) + 1
            clusters.append(_Cluster(id=cluster_id, centroid=list(vector)))
            return cluster_id
        best_cluster.centroid = _average_vectors(
            best_cluster.centroid,
            best_cluster.count,
            vector,
        )
        best_cluster.count += 1
        return best_cluster.id

    def _turn_boundaries(
        self,
        windows: list[VoiceWindow],
        region_start: float,
        region_end: float,
    ) -> list[tuple[float, float, int]]:
        current_cluster = windows[0].cluster_id
        current_start = region_start
        pending_cluster: int | None = None
        pending_count = 0
        pending_start = windows[0].started_at
        boundaries: list[tuple[float, float, int]] = []

        for window in windows[1:]:
            if window.cluster_id == current_cluster:
                pending_cluster = None
                pending_count = 0
                continue
            if window.cluster_id != pending_cluster:
                pending_cluster = window.cluster_id
                pending_count = 1
                pending_start = window.started_at
            else:
                pending_count += 1
            pending_duration = window.ended_at - pending_start
            if (
                pending_count >= self.change_debounce_windows
                and pending_duration >= self.change_confirm_seconds
            ):
                # A neural window labels its whole span, but the identity
                # decision is effectively centred in that span.  Put the
                # boundary halfway between the centres of the last old and
                # first new overlapping windows instead of at the new
                # window's (too-early) left edge.
                neural_boundary_offset = (
                    max(0.0, (self.window_seconds - self.step_seconds) / 2.0)
                    if self._uses_default_neural_clustering
                    else 0.0
                )
                boundary = min(
                    region_end,
                    max(current_start, pending_start + neural_boundary_offset),
                )
                boundaries.append((current_start, boundary, current_cluster))
                current_cluster = window.cluster_id
                current_start = boundary
                pending_cluster = None
                pending_count = 0

        boundaries.append((current_start, region_end, current_cluster))
        return boundaries

    def _turn_voiceprint(
        self,
        windows: list[VoiceWindow],
        cluster_id: int,
        turn_start: float,
        turn_end: float,
    ) -> tuple[list[float] | None, int]:
        vectors = [
            window.vector
            for window in windows
            if window.cluster_id == cluster_id
            and window.started_at < turn_end
            and window.ended_at > turn_start
        ]
        if not vectors:
            return None, 0
        centroid = vectors[0]
        for index, vector in enumerate(vectors[1:], start=1):
            centroid = _average_vectors(centroid, index, vector)
        return centroid, len(vectors)

    def _merge_short_turns(self, turns: list[SpeakerTurn]) -> list[SpeakerTurn]:
        if len(turns) <= 1:
            return turns
        merged: list[SpeakerTurn] = []
        for turn in turns:
            if not merged or not _turns_are_adjacent(merged[-1], turn):
                merged.append(turn)
                continue
            previous = merged[-1]
            same_cluster = (
                previous.local_cluster_id is not None
                and previous.local_cluster_id == turn.local_cluster_id
            )
            missing_short_voiceprint = (
                _effective_turn_voiceprint(turn) is None
                and _turn_duration_seconds(turn) < WEAK_TURN_SECONDS
            )
            if same_cluster or missing_short_voiceprint:
                reason = "same_cluster" if same_cluster else "missing_voiceprint_sticky"
                merged[-1] = self._combine_turns(previous, turn, reason)
                continue
            merged.append(turn)
        return merged

    def _make_turn(
        self,
        pcm_bytes: bytes,
        sample_rate: int,
        started_at: float,
        device_name: str | None,
        turn_start: float,
        turn_end: float,
        cluster_id: int | None,
        vector: list[float] | None,
        voiceprint_window_count: int,
        merge_reason: str | None,
    ) -> SpeakerTurn:
        speech_duration = max(0.0, turn_end - turn_start)
        turn_pcm = slice_pcm(pcm_bytes, sample_rate, turn_start, turn_end)
        speaker_voiceprint = self.voiceprint_extractor(
            turn_pcm,
            sample_rate,
            SAMPLE_WIDTH_BYTES,
        )
        return SpeakerTurn(
            source="remote",
            device_name=device_name,
            started_at=started_at + turn_start,
            ended_at=started_at + turn_end,
            sample_rate=sample_rate,
            pcm_bytes=turn_pcm,
            speaker_voiceprint=speaker_voiceprint,
            clustering_voiceprint=vector,
            local_cluster_id=cluster_id,
            voiceprint_window_count=voiceprint_window_count,
            speech_duration=speech_duration,
            merge_reason=merge_reason,
            is_confident_voiceprint=is_confident_voiceprint(
                speech_duration,
                speaker_voiceprint or vector,
                voiceprint_window_count,
            ),
        )

    def _combine_turns(
        self,
        previous: SpeakerTurn,
        current: SpeakerTurn,
        reason: str,
    ) -> SpeakerTurn:
        return combine_turns(
            previous,
            current,
            reason,
            voiceprint_extractor=self.voiceprint_extractor,
        )


class SpeakerTurnCoalescer:
    def __init__(
        self,
        voiceprint_extractor: VoiceprintExtractor = extract_voiceprint,
        continuity_similarity: float = SHORT_CONTINUITY_SIMILARITY,
        weak_turn_seconds: float = WEAK_TURN_SECONDS,
        strong_match_threshold: float = STRONG_DIFFERENT_SPEAKER_THRESHOLD,
        strong_match_margin: float = STRONG_DIFFERENT_SPEAKER_MARGIN,
    ) -> None:
        self.voiceprint_extractor = voiceprint_extractor
        self.continuity_similarity = continuity_similarity
        self.weak_turn_seconds = weak_turn_seconds
        self.strong_match_threshold = strong_match_threshold
        self.strong_match_margin = strong_match_margin

    def coalesce(
        self,
        turns: list[SpeakerTurn],
        cluster_assignments: dict[int, int | None] | None = None,
        speaker_profile_scores: SpeakerScoreProvider | None = None,
    ) -> list[SpeakerTurn]:
        if len(turns) <= 1:
            return turns
        assignments = cluster_assignments or {}
        merged: list[SpeakerTurn] = []
        index = 0
        while index < len(turns):
            turn = turns[index]
            next_turn = turns[index + 1] if index + 1 < len(turns) else None
            if next_turn is not None and not _turns_are_adjacent(turn, next_turn):
                next_turn = None
            if not merged:
                if (
                    next_turn is not None
                    and self._is_weak(turn)
                    and self._should_attach_to_next(
                        turn,
                        next_turn,
                        assignments,
                        speaker_profile_scores,
                    )
                ):
                    merged.append(self._merge(turn, next_turn, "prefix_weak_to_next"))
                    index += 2
                    continue
                merged.append(turn)
                index += 1
                continue

            previous = merged[-1]
            if _turns_are_adjacent(previous, turn) and self._should_attach_to_previous(
                previous,
                turn,
                next_turn,
                assignments,
                speaker_profile_scores,
            ):
                reason = self._merge_reason(previous, turn, next_turn, assignments)
                merged[-1] = self._merge(previous, turn, reason)
                index += 1
                continue

            merged.append(turn)
            index += 1
        return self._merge_adjacent_same_identity(merged, assignments)

    def _is_weak(self, turn: SpeakerTurn) -> bool:
        return (
            _turn_duration_seconds(turn) < self.weak_turn_seconds
            or _effective_turn_voiceprint(turn) is None
            or turn.voiceprint_window_count < CONFIDENT_VOICEPRINT_WINDOWS
            or not turn.is_confident_voiceprint
        )

    def _should_attach_to_previous(
        self,
        previous: SpeakerTurn,
        current: SpeakerTurn,
        next_turn: SpeakerTurn | None,
        assignments: dict[int, int | None],
        speaker_profile_scores: SpeakerScoreProvider | None,
    ) -> bool:
        if self._same_identity(previous, current, assignments):
            return True
        if not self._is_weak(current):
            return False
        if next_turn is not None and self._same_identity(previous, next_turn, assignments):
            # A short turn with no usable voiceprint is safe to bridge across.
            # When it has a different neural identity, however, swallowing it
            # loses real interjections from a second speaker.
            return _effective_turn_voiceprint(current) is None
        if self._has_strong_different_db_match(
            current,
            previous,
            assignments,
            speaker_profile_scores,
        ):
            return False
        if _effective_turn_voiceprint(current) is None:
            return _turn_duration_seconds(current) <= MAX_UNCERTAIN_CONTINUITY_SECONDS
        return _turn_similarity(previous, current) >= self.continuity_similarity

    def _should_attach_to_next(
        self,
        current: SpeakerTurn,
        next_turn: SpeakerTurn,
        assignments: dict[int, int | None],
        speaker_profile_scores: SpeakerScoreProvider | None,
    ) -> bool:
        if self._same_identity(current, next_turn, assignments):
            return True
        if self._has_strong_different_db_match(
            current,
            next_turn,
            assignments,
            speaker_profile_scores,
        ):
            return False
        if _effective_turn_voiceprint(current) is None:
            return _turn_duration_seconds(current) <= MAX_UNCERTAIN_CONTINUITY_SECONDS
        return _turn_similarity(current, next_turn) >= self.continuity_similarity

    def _same_identity(
        self,
        left: SpeakerTurn,
        right: SpeakerTurn,
        assignments: dict[int, int | None],
    ) -> bool:
        left_speaker = _assigned_speaker_id(left, assignments)
        right_speaker = _assigned_speaker_id(right, assignments)
        if left_speaker is not None and left_speaker == right_speaker:
            return True
        if left_speaker is not None or right_speaker is not None:
            return False
        return (
            left.local_cluster_id is not None
            and left.local_cluster_id == right.local_cluster_id
        )

    def _has_strong_different_db_match(
        self,
        current: SpeakerTurn,
        neighbor: SpeakerTurn,
        assignments: dict[int, int | None],
        speaker_profile_scores: SpeakerScoreProvider | None,
    ) -> bool:
        vector = _effective_turn_voiceprint(current)
        if speaker_profile_scores is None or vector is None:
            return False
        scores = speaker_profile_scores(vector)
        if not scores:
            return False
        best_speaker_id, best_score, is_stable = scores[0]
        second_score = scores[1][1] if len(scores) > 1 else -1.0
        if not is_stable:
            return False
        if best_speaker_id == _assigned_speaker_id(neighbor, assignments):
            return False
        return (
            best_score >= self.strong_match_threshold
            and best_score - second_score >= self.strong_match_margin
        )

    def _merge_reason(
        self,
        previous: SpeakerTurn,
        current: SpeakerTurn,
        next_turn: SpeakerTurn | None,
        assignments: dict[int, int | None],
    ) -> str:
        if self._same_identity(previous, current, assignments):
            return "same_speaker"
        if next_turn is not None and self._same_identity(previous, next_turn, assignments):
            return "weak_between_same_speaker"
        if _effective_turn_voiceprint(current) is None:
            return "missing_voiceprint_continuity"
        return "short_voiceprint_continuity"

    def _merge_adjacent_same_identity(
        self,
        turns: list[SpeakerTurn],
        assignments: dict[int, int | None],
    ) -> list[SpeakerTurn]:
        if len(turns) <= 1:
            return turns
        merged: list[SpeakerTurn] = []
        for turn in turns:
            if (
                merged
                and _turns_are_adjacent(merged[-1], turn)
                and self._same_identity(merged[-1], turn, assignments)
            ):
                merged[-1] = self._merge(merged[-1], turn, "adjacent_same_speaker")
            else:
                merged.append(turn)
        return merged

    def _merge(self, left: SpeakerTurn, right: SpeakerTurn, reason: str) -> SpeakerTurn:
        return combine_turns(
            left,
            right,
            reason,
            voiceprint_extractor=self.voiceprint_extractor,
        )


def find_speech_regions(
    pcm_bytes: bytes,
    sample_rate: int,
    sample_width_bytes: int = SAMPLE_WIDTH_BYTES,
    speech_detector: SpeechDetector | None = None,
    *,
    start_ms: int = SPEECH_REGION_START_MS,
    silero_speech_threshold: float | None = None,
    silero_silence_threshold: float | None = None,
) -> list[tuple[float, float]]:
    try:
        if speech_detector is not None:
            detector = speech_detector
        elif (
            silero_speech_threshold is not None
            and silero_silence_threshold is not None
        ):
            detector = SileroStreamingVad(
                speech_threshold=silero_speech_threshold,
                silence_threshold=silero_silence_threshold,
            )
        else:
            detector = SileroStreamingVad()
        return _find_speech_regions_with_detector(
            pcm_bytes,
            sample_rate,
            sample_width_bytes,
            detector,
            start_ms=start_ms,
        )
    except Exception as exc:
        logger.warning("Silero offline VAD failed, trying WebRTC VAD: %s", exc)
        try:
            return _find_speech_regions_with_detector(
                pcm_bytes,
                sample_rate,
                sample_width_bytes,
                WebRtcSpeechDetector(source="remote"),
                start_ms=start_ms,
            )
        except Exception as fallback_exc:
            logger.warning(
                "WebRTC offline VAD failed, using energy fallback: %s",
                fallback_exc,
            )
            return _find_speech_regions_by_energy(
                pcm_bytes,
                sample_rate,
                sample_width_bytes,
            )


def find_media_speech_regions(
    pcm_bytes: bytes,
    sample_rate: int,
    sample_width_bytes: int = SAMPLE_WIDTH_BYTES,
) -> list[tuple[float, float]]:
    """More sensitive VAD calibrated for complete offline media recordings."""
    return find_speech_regions(
        pcm_bytes,
        sample_rate,
        sample_width_bytes,
        start_ms=MEDIA_SPEECH_REGION_START_MS,
        silero_speech_threshold=MEDIA_SILERO_SPEECH_THRESHOLD,
        silero_silence_threshold=MEDIA_SILERO_SILENCE_THRESHOLD,
    )


def _find_speech_regions_with_detector(
    pcm_bytes: bytes,
    sample_rate: int,
    sample_width_bytes: int,
    detector: SpeechDetector,
    *,
    start_ms: int = SPEECH_REGION_START_MS,
) -> list[tuple[float, float]]:
    frame_bytes = int(sample_rate * FRAME_MS / 1000) * sample_width_bytes
    if frame_bytes <= 0:
        return []
    raw_regions: list[tuple[float, float]] = []
    current_start: float | None = None
    voiced_run = 0
    silent_run = 0
    pending_start = 0.0
    start_frames = max(1, round(start_ms / FRAME_MS))
    end_frames = max(1, round(SPEECH_REGION_END_MS / FRAME_MS))
    padding = SPEECH_REGION_PADDING_MS / 1000.0
    frame_count = len(pcm_bytes) // frame_bytes
    for index in range(frame_count):
        frame_start = index * frame_bytes
        frame = pcm_bytes[frame_start : frame_start + frame_bytes]
        decision = detector.process_frame(frame, sample_rate, sample_width_bytes)
        started_at = index * FRAME_MS / 1000.0
        ended_at = started_at + FRAME_MS / 1000.0
        if current_start is None:
            if decision.is_speech:
                if voiced_run == 0:
                    pending_start = started_at
                voiced_run += 1
                if voiced_run >= start_frames:
                    current_start = max(0.0, pending_start - padding)
                    silent_run = 0
            else:
                voiced_run = 0
            continue

        if decision.is_speech:
            silent_run = 0
        else:
            silent_run += 1
            if silent_run >= end_frames:
                first_silent_at = started_at - ((silent_run - 1) * FRAME_MS / 1000.0)
                region_end = min(
                    _duration_seconds(pcm_bytes, sample_rate),
                    first_silent_at + padding,
                )
                if region_end - current_start >= MIN_SPEECH_REGION_SECONDS:
                    raw_regions.append((current_start, region_end))
                current_start = None
                voiced_run = 0
                silent_run = 0
    if current_start is not None:
        sample_start = round(current_start * sample_rate)
        sample_end = len(pcm_bytes) // sample_width_bytes
        if sample_end - sample_start >= MIN_SPEECH_REGION_SECONDS * sample_rate:
            raw_regions.append((current_start, sample_end / sample_rate))
    return _merge_speech_regions(raw_regions)


def _find_speech_regions_by_energy(
    pcm_bytes: bytes,
    sample_rate: int,
    sample_width_bytes: int,
) -> list[tuple[float, float]]:
    if not pcm_bytes:
        return []
    frame_ms = 100
    frame_bytes = int(sample_rate * frame_ms / 1000) * sample_width_bytes
    if frame_bytes <= 0:
        return []
    levels = [
        normalized_pcm_rms(pcm_bytes[index : index + frame_bytes], sample_width_bytes)
        for index in range(0, len(pcm_bytes) - frame_bytes + 1, frame_bytes)
    ]
    if not levels:
        return []
    sorted_levels = sorted(levels)
    floor = sorted_levels[max(0, int(len(sorted_levels) * 0.3) - 1)]
    threshold = max(0.003, floor * 1.8)
    regions: list[tuple[float, float]] = []
    current_start: float | None = None
    for index, level in enumerate(levels):
        started_at = index * frame_ms / 1000.0
        ended_at = started_at + frame_ms / 1000.0
        if level >= threshold and current_start is None:
            current_start = started_at
        elif level < threshold and current_start is not None:
            if ended_at - current_start >= MIN_SPEAKER_TURN_SECONDS:
                regions.append((current_start, started_at))
            current_start = None
    if current_start is not None:
        sample_end = len(pcm_bytes) // sample_width_bytes
        regions.append((current_start, sample_end / sample_rate))
    if not regions and max(levels) >= threshold:
        return [(0.0, _duration_seconds(pcm_bytes, sample_rate))]
    return regions


def _merge_speech_regions(
    regions: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    if not regions:
        return []
    max_gap = SPEECH_REGION_MERGE_GAP_MS / 1000.0
    merged = [regions[0]]
    for started_at, ended_at in regions[1:]:
        previous_start, previous_end = merged[-1]
        if started_at - previous_end <= max_gap:
            merged[-1] = (previous_start, max(previous_end, ended_at))
        else:
            merged.append((started_at, ended_at))
    return merged


def _iterative_cluster_vectors(
    vectors: list[list[float]],
    threshold: float,
) -> list[int]:
    if not vectors:
        return []
    assignments: list[int] = []
    centroids: list[list[float]] = []
    counts: list[int] = []
    for vector in vectors:
        scores = [cosine_similarity(vector, centroid) for centroid in centroids]
        best_index = max(range(len(scores)), key=scores.__getitem__) if scores else -1
        if best_index < 0 or scores[best_index] < threshold:
            assignments.append(len(centroids))
            centroids.append(list(vector))
            counts.append(1)
        else:
            assignments.append(best_index)
            centroids[best_index] = _average_vectors(
                centroids[best_index], counts[best_index], vector
            )
            counts[best_index] += 1

    for _ in range(3):
        changed = False
        merged_into = list(range(len(centroids)))
        for right in range(len(centroids)):
            if merged_into[right] != right:
                continue
            best_left = -1
            best_score = threshold
            for left in range(right):
                if merged_into[left] != left:
                    continue
                score = cosine_similarity(centroids[left], centroids[right])
                if score >= best_score:
                    best_left = left
                    best_score = score
            if best_left >= 0:
                merged_into[right] = best_left
                changed = True
        if changed:
            assignments = [
                _resolve_cluster_parent(merged_into, cluster_id)
                for cluster_id in assignments
            ]

        unique_ids = sorted(set(assignments), key=lambda item: assignments.index(item))
        remap = {cluster_id: index for index, cluster_id in enumerate(unique_ids)}
        assignments = [remap[cluster_id] for cluster_id in assignments]
        centroids = []
        counts = []
        for cluster_id in range(len(unique_ids)):
            members = [
                vector
                for vector, assigned in zip(vectors, assignments)
                if assigned == cluster_id
            ]
            centroids.append(_normalized_centroid(members))
            counts.append(len(members))

        reassigned: list[int] = []
        for vector, previous in zip(vectors, assignments):
            scores = [cosine_similarity(vector, centroid) for centroid in centroids]
            best = max(range(len(scores)), key=scores.__getitem__)
            reassigned.append(best if scores[best] >= threshold else previous)
        if reassigned == assignments and not changed:
            break
        assignments = reassigned

    order = sorted(set(assignments), key=lambda item: assignments.index(item))
    final_ids = {cluster_id: index + 1 for index, cluster_id in enumerate(order)}
    return [final_ids[cluster_id] for cluster_id in assignments]


def _resolve_cluster_parent(parents: list[int], cluster_id: int) -> int:
    while parents[cluster_id] != cluster_id:
        cluster_id = parents[cluster_id]
    return cluster_id


def _normalized_centroid(vectors: list[list[float]]) -> list[float]:
    if not vectors:
        return []
    values = [
        sum(vector[index] for vector in vectors) / len(vectors)
        for index in range(len(vectors[0]))
    ]
    norm = sum(value * value for value in values) ** 0.5
    if norm <= 0:
        return values
    return [value / norm for value in values]


def _replace_turn_cluster(turn: SpeakerTurn, cluster_id: int) -> SpeakerTurn:
    return replace(turn, local_cluster_id=cluster_id)


def split_long_turns(
    turns: list[SpeakerTurn],
    max_seconds: float = MAX_TRANSCRIPTION_TURN_SECONDS,
) -> list[SpeakerTurn]:
    split: list[SpeakerTurn] = []
    for turn in turns:
        duration = _turn_duration_seconds(turn)
        if duration <= max_seconds or max_seconds <= 0:
            split.append(turn)
            continue
        part_count = max(2, int(math.ceil(duration / max_seconds)))
        if _has_audio_reference(turn):
            referenced_start = float(turn.audio_start_seconds or 0.0)
            for part_index in range(part_count):
                part_start_offset = duration * part_index / part_count
                part_end_offset = duration * (part_index + 1) / part_count
                part_duration = part_end_offset - part_start_offset
                split.append(
                    replace(
                        turn,
                        started_at=turn.started_at + part_start_offset,
                        ended_at=turn.started_at + part_end_offset,
                        pcm_bytes=b"",
                        audio_start_seconds=referenced_start + part_start_offset,
                        audio_end_seconds=referenced_start + part_end_offset,
                        speech_duration=min(
                            part_duration,
                            _turn_speech_seconds(turn) / part_count,
                        ),
                        merge_reason="long_turn_split",
                    )
                )
            continue
        samples_per_part = len(turn.pcm_bytes) // part_count
        samples_per_part -= samples_per_part % SAMPLE_WIDTH_BYTES
        byte_cursor = 0
        for part_index in range(part_count):
            byte_end = (
                len(turn.pcm_bytes)
                if part_index == part_count - 1
                else byte_cursor + samples_per_part
            )
            part_pcm = turn.pcm_bytes[byte_cursor:byte_end]
            part_start_offset = byte_cursor / SAMPLE_WIDTH_BYTES / turn.sample_rate
            part_end_offset = byte_end / SAMPLE_WIDTH_BYTES / turn.sample_rate
            part_duration = max(0.0, part_end_offset - part_start_offset)
            split.append(
                replace(
                    turn,
                    started_at=turn.started_at + part_start_offset,
                    ended_at=turn.started_at + part_end_offset,
                    pcm_bytes=part_pcm,
                    speech_duration=min(
                        part_duration,
                        _turn_speech_seconds(turn) / part_count,
                    ),
                    merge_reason="long_turn_split",
                )
            )
            byte_cursor = byte_end
    return split


def slice_pcm(
    pcm_bytes: bytes,
    sample_rate: int,
    start_seconds: float,
    end_seconds: float,
) -> bytes:
    sample_start = max(0, int(round(start_seconds * sample_rate)))
    sample_end = max(sample_start, int(round(end_seconds * sample_rate)))
    byte_start = sample_start * SAMPLE_WIDTH_BYTES
    byte_end = sample_end * SAMPLE_WIDTH_BYTES
    return pcm_bytes[byte_start:byte_end]


def combine_turns(
    left: SpeakerTurn,
    right: SpeakerTurn,
    reason: str,
    voiceprint_extractor: VoiceprintExtractor = extract_voiceprint,
) -> SpeakerTurn:
    shared_audio_path = _shared_audio_path(left, right)
    pcm_bytes = b"" if shared_audio_path is not None else left.pcm_bytes + right.pcm_bytes
    speech_duration = _turn_speech_seconds(left) + _turn_speech_seconds(right)
    window_count = left.voiceprint_window_count + right.voiceprint_window_count
    vector = (
        voiceprint_extractor(
            pcm_bytes,
            left.sample_rate,
            SAMPLE_WIDTH_BYTES,
        )
        if pcm_bytes
        else _combined_speaker_voiceprint(left, right)
    )
    inherited_confident = False
    if vector is None:
        vector, inherited_confident = _inherited_voiceprint(left, right)
    clustering_vector = _combined_clustering_voiceprint(left, right)
    local_cluster_id = (
        left.local_cluster_id if left.local_cluster_id is not None else right.local_cluster_id
    )
    is_confident = (
        is_confident_voiceprint(
            speech_duration,
            vector or clustering_vector,
            window_count,
        )
        or inherited_confident
    )
    return SpeakerTurn(
        source=left.source,
        device_name=left.device_name or right.device_name,
        started_at=left.started_at,
        ended_at=right.ended_at,
        sample_rate=left.sample_rate,
        pcm_bytes=pcm_bytes,
        speaker_voiceprint=vector,
        clustering_voiceprint=clustering_vector,
        local_cluster_id=local_cluster_id,
        voiceprint_window_count=window_count,
        speech_duration=speech_duration,
        merge_reason=reason,
        is_confident_voiceprint=is_confident,
        audio_path=shared_audio_path,
        audio_start_seconds=(
            min(
                float(left.audio_start_seconds or 0.0),
                float(right.audio_start_seconds or 0.0),
            )
            if shared_audio_path is not None
            else None
        ),
        audio_end_seconds=(
            max(
                float(left.audio_end_seconds or 0.0),
                float(right.audio_end_seconds or 0.0),
            )
            if shared_audio_path is not None
            else None
        ),
    )


def is_confident_voiceprint(
    speech_duration: float,
    vector: list[float] | None,
    window_count: int,
) -> bool:
    return (
        vector is not None
        and speech_duration >= CONFIDENT_VOICEPRINT_SECONDS
        and window_count >= CONFIDENT_VOICEPRINT_WINDOWS
    )


def _inherited_voiceprint(
    left: SpeakerTurn,
    right: SpeakerTurn,
) -> tuple[list[float] | None, bool]:
    if left.is_confident_voiceprint and left.speaker_voiceprint is not None:
        return left.speaker_voiceprint, True
    if right.is_confident_voiceprint and right.speaker_voiceprint is not None:
        return right.speaker_voiceprint, True
    if left.speaker_voiceprint is not None:
        return left.speaker_voiceprint, False
    if right.speaker_voiceprint is not None:
        return right.speaker_voiceprint, False
    return None, False


def _combined_speaker_voiceprint(
    left: SpeakerTurn,
    right: SpeakerTurn,
) -> list[float] | None:
    left_vector = left.speaker_voiceprint
    right_vector = right.speaker_voiceprint
    if left_vector is None:
        return right_vector
    if right_vector is None or len(left_vector) != len(right_vector):
        return left_vector
    left_weight = max(0.001, _turn_speech_seconds(left))
    right_weight = max(0.001, _turn_speech_seconds(right))
    total = left_weight + right_weight
    values = [
        ((left_value * left_weight) + (right_value * right_weight)) / total
        for left_value, right_value in zip(left_vector, right_vector)
    ]
    norm = sum(value * value for value in values) ** 0.5
    if norm <= 0:
        return values
    return [value / norm for value in values]


def _has_audio_reference(turn: SpeakerTurn) -> bool:
    return (
        turn.audio_path is not None
        and turn.audio_start_seconds is not None
        and turn.audio_end_seconds is not None
    )


def _shared_audio_path(left: SpeakerTurn, right: SpeakerTurn) -> str | None:
    if not _has_audio_reference(left) or not _has_audio_reference(right):
        return None
    if left.audio_path != right.audio_path:
        return None
    return left.audio_path


def _turns_are_adjacent(left: SpeakerTurn, right: SpeakerTurn) -> bool:
    sample_rate = left.sample_rate
    if sample_rate <= 0 or sample_rate != right.sample_rate:
        return False
    if not _boundaries_are_adjacent(left.ended_at, right.started_at, sample_rate):
        return False
    if not (_has_audio_reference(left) or _has_audio_reference(right)):
        return True
    left_end = left.audio_end_seconds
    right_start = right.audio_start_seconds
    return (
        _shared_audio_path(left, right) is not None
        and left_end is not None
        and right_start is not None
        and _boundaries_are_adjacent(left_end, right_start, sample_rate)
    )


def _boundaries_are_adjacent(end: float, start: float, sample_rate: int) -> bool:
    gap = abs(start - end)
    # Absolute timestamps can round a one-sample gap up by one float step.
    rounding_margin = max(math.ulp(end), math.ulp(start))
    return math.isfinite(gap) and gap <= 1.0 / sample_rate + rounding_margin


def _turn_duration_seconds(turn: SpeakerTurn) -> float:
    return max(0.0, turn.ended_at - turn.started_at)


def _turn_speech_seconds(turn: SpeakerTurn) -> float:
    if turn.speech_duration is not None:
        return max(0.0, turn.speech_duration)
    return _turn_duration_seconds(turn)


def _effective_turn_voiceprint(turn: SpeakerTurn) -> list[float] | None:
    return turn.clustering_voiceprint or turn.speaker_voiceprint


def _turn_similarity(left: SpeakerTurn, right: SpeakerTurn) -> float:
    left_vector = _effective_turn_voiceprint(left)
    right_vector = _effective_turn_voiceprint(right)
    if left_vector is None or right_vector is None:
        return -1.0
    return cosine_similarity(left_vector, right_vector)


def _combined_clustering_voiceprint(
    left: SpeakerTurn,
    right: SpeakerTurn,
) -> list[float] | None:
    left_vector = left.clustering_voiceprint or left.speaker_voiceprint
    right_vector = right.clustering_voiceprint or right.speaker_voiceprint
    if left_vector is None:
        return right_vector
    if right_vector is None:
        return left_vector
    if len(left_vector) != len(right_vector):
        return left_vector
    left_weight = max(1, left.voiceprint_window_count)
    right_weight = max(1, right.voiceprint_window_count)
    total = left_weight + right_weight
    values = [
        ((left_value * left_weight) + (right_value * right_weight)) / total
        for left_value, right_value in zip(left_vector, right_vector)
    ]
    norm = sum(value * value for value in values) ** 0.5
    if norm <= 0:
        return values
    return [value / norm for value in values]


def _assigned_speaker_id(
    turn: SpeakerTurn,
    assignments: dict[int, int | None],
) -> int | None:
    if turn.local_cluster_id is None:
        return None
    return assignments.get(turn.local_cluster_id)


def _duration_seconds(pcm_bytes: bytes, sample_rate: int) -> float:
    if sample_rate <= 0:
        return 0.0
    return len(pcm_bytes) / SAMPLE_WIDTH_BYTES / sample_rate


def _average_vectors(left: list[float], left_count: int, right: list[float]) -> list[float]:
    total = left_count + 1
    averaged = [
        ((left_value * left_count) + right_value) / total
        for left_value, right_value in zip(left, right)
    ]
    norm = sum(value * value for value in averaged) ** 0.5
    if norm <= 0:
        return averaged
    return [round(value / norm, 6) for value in averaged]


def _emit_progress(
    callback: SpeakerTurnProgress | None,
    stage: str,
    completed_units: int,
    total_units: int | None,
    detail: str | None,
) -> None:
    if callback is None:
        return
    callback(stage, completed_units, total_units, detail)
