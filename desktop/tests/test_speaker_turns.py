from __future__ import annotations

import struct
import unittest
from dataclasses import replace

from pretty_listener.models import SpeakerTurn
from pretty_listener.speaker_turns import (
    SPEAKER_RECLUSTER_THRESHOLD,
    SpeakerTurnAnalyzer,
    SpeakerTurnCoalescer,
    VoiceWindow,
    _iterative_cluster_vectors,
    combine_turns,
    split_long_turns,
)


class SpeakerTurnAnalyzerTest(unittest.TestCase):
    def test_default_neural_threshold_groups_moderately_similar_embeddings(self) -> None:
        vectors = [
            [1.0, 0.0, 0.0],
            [0.35, 0.93675, 0.0],
            [-1.0, 0.0, 0.0],
            [-0.35, -0.93675, 0.0],
        ]

        clusters = _iterative_cluster_vectors(vectors, SPEAKER_RECLUSTER_THRESHOLD)

        self.assertEqual(clusters[0], clusters[1])
        self.assertEqual(clusters[2], clusters[3])
        self.assertNotEqual(clusters[0], clusters[2])

    def test_global_clustering_joins_non_adjacent_identity_fragments(self) -> None:
        vectors = [
            [1.0, 0.0],
            [0.0, 1.0],
            [0.98, 0.2],
            [-0.1, 0.995],
        ]

        clusters = _iterative_cluster_vectors(vectors, 0.8)

        self.assertEqual([1, 2, 1, 2], clusters)

    def test_one_speaker_without_pause_is_one_turn(self) -> None:
        analyzer = _fake_analyzer()

        turns = analyzer.analyze(_speaker_pcm([("a", 3.0)]), 16_000, "remote", 100.0)

        self.assertEqual(1, len(turns))
        self.assertEqual(100.0, round(turns[0].started_at, 1))
        self.assertEqual(103.0, round(turns[0].ended_at, 1))
        self.assertEqual(1, turns[0].local_cluster_id)

    def test_same_speaker_keeps_timestamps_and_pcm_after_pause(self) -> None:
        sample_rate = 16_000
        first_pcm = struct.pack("<h", 1000) * (2 * sample_rate)
        second_pcm = struct.pack("<h", 2000) * (2 * sample_rate)
        silence = b"\0\0" * (38 * sample_rate)
        analyzer = SpeakerTurnAnalyzer(
            voiceprint_extractor=_voiceprint_from_sign,
            speech_region_finder=lambda pcm, rate, width: [(0.0, 2.0), (40.0, 42.0)],
        )

        turns = analyzer.analyze(
            first_pcm + silence + second_pcm, sample_rate, "remote", 0.0
        )
        parts = split_long_turns(_fake_coalescer().coalesce(turns))

        self.assertEqual(
            [(0.0, 2.0), (40.0, 42.0)],
            [(part.started_at, part.ended_at) for part in parts],
        )
        self.assertIsNotNone(parts[0].local_cluster_id)
        self.assertEqual(parts[0].local_cluster_id, parts[1].local_cluster_id)
        self.assertEqual([first_pcm, second_pcm], [part.pcm_bytes for part in parts])

    def test_analyzer_preserves_short_unknown_turn_after_pause(self) -> None:
        analyzer = SpeakerTurnAnalyzer(
            voiceprint_extractor=lambda pcm, rate, width: None,
            speech_region_finder=lambda pcm, rate, width: [(0.0, 2.0), (4.0, 4.5)],
        )

        turns = analyzer.analyze(_speaker_pcm([("a", 4.5)]), 16_000, "remote", 0.0)

        self.assertEqual([0.0, 4.0], [turn.started_at for turn in turns])

    def test_two_speakers_without_three_seconds_silence_are_split(self) -> None:
        analyzer = _fake_analyzer()

        turns = analyzer.analyze(
            _speaker_pcm([("a", 2.0), ("b", 2.0)]),
            16_000,
            "remote",
            50.0,
        )

        self.assertEqual(2, len(turns))
        self.assertEqual([50.0, 52.0], [round(turn.started_at, 1) for turn in turns])
        self.assertEqual([52.0, 54.0], [round(turn.ended_at, 1) for turn in turns])
        self.assertNotEqual(turns[0].local_cluster_id, turns[1].local_cluster_id)

    def test_neural_clustering_vector_is_separate_from_database_voiceprint(self) -> None:
        analyzer = SpeakerTurnAnalyzer(
            voiceprint_extractor=lambda pcm, rate, width: [1.0, 0.0],
            clustering_voiceprint_extractor=_voiceprint_from_sign,
            speech_region_finder=lambda pcm, rate, width: [
                (0.0, len(pcm) / 2 / rate)
            ],
            window_seconds=1.0,
            step_seconds=0.5,
            cluster_threshold=0.95,
            change_debounce_windows=1,
            min_turn_seconds=0.5,
        )

        turns = analyzer.analyze(
            _speaker_pcm([("a", 2.0), ("b", 2.0)]),
            16_000,
            "remote",
            0.0,
        )

        self.assertEqual(2, len(turns))
        self.assertEqual([[1.0, 0.0], [1.0, 0.0]], [t.speaker_voiceprint for t in turns])
        self.assertNotEqual(
            turns[0].clustering_voiceprint,
            turns[1].clustering_voiceprint,
        )

    def test_speaker_a_b_a_reuses_cluster_and_creates_three_turns(self) -> None:
        analyzer = _fake_analyzer()

        turns = analyzer.analyze(
            _speaker_pcm([("a", 2.0), ("b", 2.0), ("a", 2.0)]),
            16_000,
            "remote",
            10.0,
        )

        self.assertEqual(3, len(turns))
        self.assertEqual(
            [turns[0].local_cluster_id, turns[1].local_cluster_id, turns[0].local_cluster_id],
            [turn.local_cluster_id for turn in turns],
        )
        self.assertEqual([10.0, 12.0, 14.0], [round(turn.started_at, 1) for turn in turns])

    def test_no_speech_regions_produce_no_turns(self) -> None:
        analyzer = SpeakerTurnAnalyzer(
            voiceprint_extractor=_voiceprint_from_sign,
            speech_region_finder=lambda pcm, rate, width: [],
        )

        self.assertEqual([], analyzer.analyze(_speaker_pcm([("a", 2.0)]), 16_000, "remote", 0.0))

    def test_progress_reports_voiceprint_windows(self) -> None:
        analyzer = _fake_analyzer()
        events: list[tuple[str, int, int | None, str | None]] = []

        analyzer.analyze(
            _speaker_pcm([("a", 3.0)]),
            16_000,
            "remote",
            0.0,
            progress_callback=lambda stage, done, total, detail: events.append(
                (stage, done, total, detail)
            ),
        )

        voice_events = [event for event in events if event[0] == "voiceprint_windows"]
        self.assertGreaterEqual(len(voice_events), 2)
        self.assertEqual((0, 5), voice_events[0][1:3])
        self.assertEqual((5, 5), voice_events[-1][1:3])
        self.assertIn("turn_cutting", [event[0] for event in events])

    def test_neural_boundaries_account_for_overlapping_window_centres(self) -> None:
        analyzer = SpeakerTurnAnalyzer(
            window_seconds=1.5,
            step_seconds=0.5,
            change_debounce_windows=2,
            change_confirm_seconds=1.2,
        )
        windows = [
            VoiceWindow(0.0, 1.5, [1.0], 1),
            VoiceWindow(0.5, 2.0, [1.0], 1),
            VoiceWindow(1.0, 2.5, [0.0], 2),
            VoiceWindow(1.5, 3.0, [0.0], 2),
        ]

        boundaries = analyzer._turn_boundaries(windows, 0.0, 3.0)

        self.assertEqual([(0.0, 1.5, 1), (1.5, 3.0, 2)], boundaries)


class SpeakerTurnCoalescerTest(unittest.TestCase):
    def test_short_unknown_turn_stays_separate_across_pause(self) -> None:
        coalescer = _fake_coalescer()
        first = _turn(0.0, 2.0, [1.0, 0.0], cluster_id=1, windows=3)
        second = _turn(3.0, 3.75, None, cluster_id=None, windows=0)

        for turns in (
            [first, second],
            [
                replace(second, started_at=0.0, ended_at=0.75),
                replace(first, started_at=2.0, ended_at=4.0),
            ],
        ):
            with self.subTest(unknown_first=turns[0].local_cluster_id is None):
                result = coalescer.coalesce(turns)

                self.assertEqual(2, len(result))
                self.assertEqual(turns, result)

    def test_same_speaker_merges_within_one_sample(self) -> None:
        coalescer = _fake_coalescer()
        first = _turn(10.0, 12.0, [1.0, 0.0], cluster_id=1, windows=3)
        second = _turn(12.0, 14.0, [1.0, 0.0], cluster_id=1, windows=3)

        for gap_samples, expected_count in ((-2, 2), (-1, 1), (0, 1), (1, 1), (2, 2)):
            with self.subTest(gap_samples=gap_samples):
                gap = gap_samples / first.sample_rate
                turns = [
                    first,
                    replace(
                        second,
                        started_at=second.started_at + gap,
                        ended_at=second.ended_at + gap,
                    ),
                ]

                result = coalescer.coalesce(turns)

                self.assertEqual(expected_count, len(result))
                self.assertEqual(
                    first.pcm_bytes + second.pcm_bytes,
                    b"".join(turn.pcm_bytes for turn in result),
                )

    def test_short_unknown_after_speaker_attaches_to_previous(self) -> None:
        coalescer = _fake_coalescer()

        turns = coalescer.coalesce(
            [
                _turn(0.0, 2.0, [1.0, 0.0], cluster_id=1, windows=3),
                _turn(2.0, 2.8, None, cluster_id=None, windows=0),
            ]
        )

        self.assertEqual(1, len(turns))
        self.assertEqual(0.0, turns[0].started_at)
        self.assertEqual(2.8, turns[0].ended_at)
        self.assertEqual("missing_voiceprint_continuity", turns[0].merge_reason)

    def test_vectorless_weak_middle_between_same_speaker_is_merged(self) -> None:
        coalescer = _fake_coalescer()

        turns = coalescer.coalesce(
            [
                _turn(0.0, 2.0, [1.0, 0.0], cluster_id=1, windows=3),
                _turn(2.0, 3.0, None, cluster_id=None, windows=0),
                _turn(3.0, 5.0, [1.0, 0.0], cluster_id=1, windows=3),
            ]
        )

        self.assertEqual(1, len(turns))
        self.assertEqual(0.0, turns[0].started_at)
        self.assertEqual(5.0, turns[0].ended_at)
        self.assertEqual(1, turns[0].local_cluster_id)

    def test_vectorless_middle_uses_next_speaker_only_when_adjacent(self) -> None:
        turns = [
            _turn(0.0, 2.0, [1.0, 0.0], cluster_id=1, windows=3),
            _turn(2.0, 3.5, None, cluster_id=None, windows=0),
            _turn(5.0, 7.0, [1.0, 0.0], cluster_id=1, windows=3),
        ]

        result = _fake_coalescer().coalesce(turns)

        self.assertEqual([0.0, 2.0, 5.0], [turn.started_at for turn in result])

    def test_different_weak_middle_between_same_speaker_is_preserved(self) -> None:
        coalescer = _fake_coalescer()

        turns = coalescer.coalesce(
            [
                _turn(0.0, 2.0, [1.0, 0.0], cluster_id=1, windows=3),
                _turn(2.0, 3.0, [0.0, 1.0], cluster_id=2, windows=1),
                _turn(3.0, 5.0, [1.0, 0.0], cluster_id=1, windows=3),
            ]
        )

        self.assertEqual(3, len(turns))
        self.assertEqual([1, 2, 1], [turn.local_cluster_id for turn in turns])

    def test_combined_neural_voiceprint_can_be_confident_without_legacy_vector(self) -> None:
        left = replace(
            _turn(0.0, 1.0, None, cluster_id=1, windows=1),
            clustering_voiceprint=[1.0, 0.0],
        )
        right = replace(
            _turn(1.0, 2.0, None, cluster_id=1, windows=1),
            clustering_voiceprint=[1.0, 0.0],
        )

        combined = combine_turns(
            left,
            right,
            "same_cluster",
            voiceprint_extractor=lambda pcm, rate, width: None,
        )

        self.assertTrue(combined.is_confident_voiceprint)

    def test_confident_different_speaker_is_not_merged(self) -> None:
        coalescer = _fake_coalescer()

        turns = coalescer.coalesce(
            [
                _turn(0.0, 2.0, [1.0, 0.0], cluster_id=1, windows=3),
                _turn(2.0, 4.0, [0.0, 1.0], cluster_id=2, windows=3),
            ]
        )

        self.assertEqual(2, len(turns))

    def test_neural_only_different_speaker_is_not_treated_as_missing(self) -> None:
        coalescer = _fake_coalescer()
        turns = [
            _turn(0.0, 2.0, None, cluster_id=1, windows=3),
            _turn(2.0, 3.0, None, cluster_id=2, windows=1),
        ]
        turns[0] = replace(
            turns[0],
            clustering_voiceprint=[1.0, 0.0],
            is_confident_voiceprint=True,
        )
        turns[1] = replace(
            turns[1],
            clustering_voiceprint=[0.0, 1.0],
        )

        result = coalescer.coalesce(turns)

        self.assertEqual(2, len(result))

    def test_analyzer_does_not_merge_short_turn_with_neural_voiceprint(self) -> None:
        analyzer = SpeakerTurnAnalyzer(
            voiceprint_extractor=lambda pcm, rate, width: None,
            clustering_voiceprint_extractor=_voiceprint_from_sign,
            speech_region_finder=lambda pcm, rate, width: [
                (0.0, len(pcm) / 2 / rate)
            ],
            window_seconds=1.0,
            step_seconds=0.5,
            cluster_threshold=0.95,
            change_debounce_windows=1,
            min_turn_seconds=0.5,
            change_confirm_seconds=0.5,
        )

        result = analyzer.analyze(
            _speaker_pcm([("a", 2.0), ("b", 1.0)]),
            16_000,
            "remote",
            0.0,
        )

        self.assertEqual(2, len(result))
        self.assertNotEqual(
            result[0].clustering_voiceprint,
            result[1].clustering_voiceprint,
        )

    def test_strong_db_match_to_other_speaker_prevents_short_merge(self) -> None:
        coalescer = _fake_coalescer()

        turns = coalescer.coalesce(
            [
                _turn(0.0, 2.0, [1.0, 0.0], cluster_id=1, windows=3),
                _turn(2.0, 3.0, [0.0, 1.0], cluster_id=2, windows=1),
            ],
            cluster_assignments={1: 1},
            speaker_profile_scores=lambda vector: [(2, 0.99, True), (1, 0.1, True)],
        )

        self.assertEqual(2, len(turns))

    def test_long_missing_voiceprint_is_not_blindly_merged(self) -> None:
        coalescer = _fake_coalescer()

        turns = coalescer.coalesce(
            [
                _turn(0.0, 2.0, [1.0, 0.0], cluster_id=1, windows=3),
                _turn(2.0, 4.0, None, cluster_id=None, windows=0),
            ]
        )

        self.assertEqual(2, len(turns))

    def test_long_turn_is_split_into_bounded_ordered_parts(self) -> None:
        turn = _turn(10.0, 75.0, [1.0, 0.0], cluster_id=1, windows=20)

        parts = split_long_turns([turn], max_seconds=30.0)

        self.assertEqual(3, len(parts))
        self.assertEqual(10.0, parts[0].started_at)
        self.assertEqual(75.0, parts[-1].ended_at)
        self.assertTrue(
            all(part.ended_at - part.started_at <= 30.0 for part in parts)
        )
        self.assertEqual(
            [part.ended_at for part in parts[:-1]],
            [part.started_at for part in parts[1:]],
        )

    def test_referenced_turns_merge_without_copying_pcm(self) -> None:
        coalescer = _fake_coalescer()
        first = replace(
            _turn(10.0, 12.0, [1.0, 0.0], cluster_id=1, windows=3),
            pcm_bytes=b"",
            audio_path="/tmp/source.wav",
            audio_start_seconds=0.0,
            audio_end_seconds=2.0,
        )
        second = replace(
            _turn(12.0, 13.0, None, cluster_id=None, windows=0),
            pcm_bytes=b"",
            audio_path="/tmp/source.wav",
            audio_start_seconds=2.0,
            audio_end_seconds=3.0,
        )

        result = coalescer.coalesce([first, second])

        self.assertEqual(1, len(result))
        self.assertEqual(b"", result[0].pcm_bytes)
        self.assertEqual("/tmp/source.wav", result[0].audio_path)
        self.assertEqual(0.0, result[0].audio_start_seconds)
        self.assertEqual(3.0, result[0].audio_end_seconds)

    def test_referenced_turns_keep_wav_offsets_across_pause(self) -> None:
        coalescer = _fake_coalescer()
        first = replace(
            _turn(10.0, 12.0, [1.0, 0.0], cluster_id=1, windows=3),
            pcm_bytes=b"",
            audio_path="/tmp/synthetic-speaker-turns.wav",
            audio_start_seconds=0.0,
            audio_end_seconds=2.0,
        )
        second = replace(
            first,
            started_at=50.0,
            ended_at=52.0,
            audio_start_seconds=40.0,
            audio_end_seconds=42.0,
        )

        for turn in (
            second,
            replace(second, started_at=12.0, ended_at=14.0),
            replace(second, audio_start_seconds=2.0, audio_end_seconds=4.0),
        ):
            with self.subTest(started_at=turn.started_at, offset=turn.audio_start_seconds):
                result = coalescer.coalesce([first, turn])

                self.assertEqual(2, len(result))
                self.assertEqual([first, turn], result)

    def test_referenced_long_turn_splits_by_audio_offsets(self) -> None:
        turn = replace(
            _turn(10.0, 75.0, [1.0, 0.0], cluster_id=1, windows=20),
            pcm_bytes=b"",
            audio_path="/tmp/source.wav",
            audio_start_seconds=5.0,
            audio_end_seconds=70.0,
        )

        parts = split_long_turns([turn], max_seconds=30.0)

        self.assertEqual(3, len(parts))
        self.assertEqual(5.0, parts[0].audio_start_seconds)
        self.assertEqual(70.0, parts[-1].audio_end_seconds)
        self.assertTrue(all(part.pcm_bytes == b"" for part in parts))


def _fake_analyzer() -> SpeakerTurnAnalyzer:
    return SpeakerTurnAnalyzer(
        voiceprint_extractor=_voiceprint_from_sign,
        speech_region_finder=lambda pcm, rate, width: [(0.0, len(pcm) / 2 / rate)],
        window_seconds=1.0,
        step_seconds=0.5,
        cluster_threshold=0.95,
        change_debounce_windows=1,
        min_turn_seconds=0.5,
    )


def _fake_coalescer() -> SpeakerTurnCoalescer:
    return SpeakerTurnCoalescer(
        voiceprint_extractor=lambda pcm, rate, width: None,
    )


def _turn(
    started_at: float,
    ended_at: float,
    vector: list[float] | None,
    cluster_id: int | None,
    windows: int,
) -> SpeakerTurn:
    duration = ended_at - started_at
    return SpeakerTurn(
        source="remote",
        started_at=started_at,
        ended_at=ended_at,
        sample_rate=16_000,
        pcm_bytes=b"\0\0" * int(16_000 * duration),
        speaker_voiceprint=vector,
        local_cluster_id=cluster_id,
        voiceprint_window_count=windows,
        speech_duration=duration,
        is_confident_voiceprint=(
            vector is not None
            and duration >= 1.8
            and windows >= 2
        ),
    )


def _voiceprint_from_sign(pcm_bytes: bytes, sample_rate: int, sample_width_bytes: int):
    if not pcm_bytes:
        return None
    first_sample = struct.unpack("<h", pcm_bytes[:2])[0]
    return [1.0, 0.0] if first_sample >= 0 else [0.0, 1.0]


def _speaker_pcm(parts: list[tuple[str, float]]) -> bytes:
    chunks: list[bytes] = []
    for speaker, seconds in parts:
        value = 1000 if speaker == "a" else -1000
        frame_count = int(16_000 * seconds)
        chunks.append(struct.pack("<h", value) * frame_count)
    return b"".join(chunks)


if __name__ == "__main__":
    unittest.main()
