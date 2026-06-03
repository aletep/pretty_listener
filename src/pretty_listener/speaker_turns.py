from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .config import FRAME_MS, SAMPLE_WIDTH_BYTES
from .models import SpeakerTurn
from .segmentation import SileroStreamingVad, SpeechDetector, normalized_pcm_rms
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

SPEAKER_WINDOW_SECONDS = 1.5
SPEAKER_WINDOW_STEP_SECONDS = 0.5
SPEAKER_CLUSTER_THRESHOLD = 0.90
SPEAKER_CHANGE_DEBOUNCE_WINDOWS = 2
MIN_SPEAKER_TURN_SECONDS = 0.8
CONFIDENT_VOICEPRINT_SECONDS = 1.8
CONFIDENT_VOICEPRINT_WINDOWS = 2
WEAK_TURN_SECONDS = 2.5
SPEAKER_CHANGE_CONFIRM_SECONDS = 1.2
SHORT_CONTINUITY_SIMILARITY = 0.88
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
        speech_region_finder: SpeechRegionFinder | None = None,
        window_seconds: float = SPEAKER_WINDOW_SECONDS,
        step_seconds: float = SPEAKER_WINDOW_STEP_SECONDS,
        cluster_threshold: float = SPEAKER_CLUSTER_THRESHOLD,
        change_debounce_windows: int = SPEAKER_CHANGE_DEBOUNCE_WINDOWS,
        min_turn_seconds: float = MIN_SPEAKER_TURN_SECONDS,
        change_confirm_seconds: float = SPEAKER_CHANGE_CONFIRM_SECONDS,
    ) -> None:
        self.voiceprint_extractor = voiceprint_extractor
        self.speech_region_finder = speech_region_finder or find_speech_regions
        self.window_seconds = window_seconds
        self.step_seconds = step_seconds
        self.cluster_threshold = cluster_threshold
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

        merged_turns = self._merge_short_turns(turns)
        _emit_progress(
            progress_callback,
            "turn_cutting",
            len(merged_turns),
            max(1, len(merged_turns)),
            f"{len(merged_turns)} turns",
        )
        return merged_turns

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

        windows: list[VoiceWindow] = []
        for window_start in starts:
            window_end = min(region_end, window_start + window_seconds)
            if window_end - window_start < self.min_turn_seconds:
                continue
            window_pcm = slice_pcm(pcm_bytes, sample_rate, window_start, window_end)
            vector = self.voiceprint_extractor(
                window_pcm,
                sample_rate,
                SAMPLE_WIDTH_BYTES,
            )
            if window_processed is not None:
                window_processed()
            if vector is None:
                continue
            cluster_id = self._assign_cluster(clusters, vector)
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
        return self.voiceprint_extractor(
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

    def _assign_cluster(self, clusters: list[_Cluster], vector: list[float]) -> int:
        best_cluster: _Cluster | None = None
        best_score = -1.0
        for cluster in clusters:
            score = cosine_similarity(vector, cluster.centroid)
            if score > best_score:
                best_score = score
                best_cluster = cluster
        if best_cluster is None or best_score < self.cluster_threshold:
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
                boundary = max(current_start, pending_start)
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
            if not merged:
                merged.append(turn)
                continue
            previous = merged[-1]
            same_cluster = (
                previous.local_cluster_id is not None
                and previous.local_cluster_id == turn.local_cluster_id
            )
            missing_short_voiceprint = (
                turn.speaker_voiceprint is None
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
        return SpeakerTurn(
            source="remote",
            device_name=device_name,
            started_at=started_at + turn_start,
            ended_at=started_at + turn_end,
            sample_rate=sample_rate,
            pcm_bytes=slice_pcm(pcm_bytes, sample_rate, turn_start, turn_end),
            speaker_voiceprint=vector,
            local_cluster_id=cluster_id,
            voiceprint_window_count=voiceprint_window_count,
            speech_duration=speech_duration,
            merge_reason=merge_reason,
            is_confident_voiceprint=is_confident_voiceprint(
                speech_duration,
                vector,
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
            if self._should_attach_to_previous(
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
            or turn.speaker_voiceprint is None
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
            return True
        if self._has_strong_different_db_match(
            current,
            previous,
            assignments,
            speaker_profile_scores,
        ):
            return False
        if current.speaker_voiceprint is None:
            return True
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
        if current.speaker_voiceprint is None:
            return True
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
        if speaker_profile_scores is None or current.speaker_voiceprint is None:
            return False
        scores = speaker_profile_scores(current.speaker_voiceprint)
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
        if current.speaker_voiceprint is None:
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
            if merged and self._same_identity(merged[-1], turn, assignments):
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
) -> list[tuple[float, float]]:
    try:
        detector = speech_detector or SileroStreamingVad()
        return _find_speech_regions_with_detector(
            pcm_bytes,
            sample_rate,
            sample_width_bytes,
            detector,
        )
    except Exception:
        return _find_speech_regions_by_energy(pcm_bytes, sample_rate, sample_width_bytes)


def _find_speech_regions_with_detector(
    pcm_bytes: bytes,
    sample_rate: int,
    sample_width_bytes: int,
    detector: SpeechDetector,
) -> list[tuple[float, float]]:
    frame_bytes = int(sample_rate * FRAME_MS / 1000) * sample_width_bytes
    if frame_bytes <= 0:
        return []
    regions: list[tuple[float, float]] = []
    current_start: float | None = None
    frame_count = len(pcm_bytes) // frame_bytes
    for index in range(frame_count):
        frame_start = index * frame_bytes
        frame = pcm_bytes[frame_start : frame_start + frame_bytes]
        decision = detector.process_frame(frame, sample_rate, sample_width_bytes)
        started_at = index * FRAME_MS / 1000.0
        ended_at = started_at + FRAME_MS / 1000.0
        if decision.is_speech and current_start is None:
            current_start = started_at
        elif not decision.is_speech and current_start is not None:
            if ended_at - current_start >= MIN_SPEAKER_TURN_SECONDS:
                regions.append((current_start, started_at))
            current_start = None
    if current_start is not None:
        regions.append((current_start, frame_count * FRAME_MS / 1000.0))
    if not regions and normalized_pcm_rms(pcm_bytes, sample_width_bytes) > 0.002:
        return [(0.0, _duration_seconds(pcm_bytes, sample_rate))]
    return regions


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
        regions.append((current_start, len(levels) * frame_ms / 1000.0))
    if not regions and max(levels) >= threshold:
        return [(0.0, _duration_seconds(pcm_bytes, sample_rate))]
    return regions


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
    pcm_bytes = left.pcm_bytes + right.pcm_bytes
    speech_duration = _turn_speech_seconds(left) + _turn_speech_seconds(right)
    window_count = left.voiceprint_window_count + right.voiceprint_window_count
    vector = voiceprint_extractor(
        pcm_bytes,
        left.sample_rate,
        SAMPLE_WIDTH_BYTES,
    )
    inherited_confident = False
    if vector is None:
        vector, inherited_confident = _inherited_voiceprint(left, right)
    local_cluster_id = (
        left.local_cluster_id if left.local_cluster_id is not None else right.local_cluster_id
    )
    is_confident = (
        is_confident_voiceprint(speech_duration, vector, window_count)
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
        local_cluster_id=local_cluster_id,
        voiceprint_window_count=window_count,
        speech_duration=speech_duration,
        merge_reason=reason,
        is_confident_voiceprint=is_confident,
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


def _turn_duration_seconds(turn: SpeakerTurn) -> float:
    return max(0.0, turn.ended_at - turn.started_at)


def _turn_speech_seconds(turn: SpeakerTurn) -> float:
    if turn.speech_duration is not None:
        return max(0.0, turn.speech_duration)
    return _turn_duration_seconds(turn)


def _turn_similarity(left: SpeakerTurn, right: SpeakerTurn) -> float:
    if left.speaker_voiceprint is None or right.speaker_voiceprint is None:
        return -1.0
    return cosine_similarity(left.speaker_voiceprint, right.speaker_voiceprint)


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
