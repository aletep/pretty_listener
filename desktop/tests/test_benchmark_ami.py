from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from pretty_listener.benchmark_ami import (
    DiarizationSegment,
    SPEAKER_ASSIGNMENT_POLICY_REVISION,
    TimedWord,
    build_argument_parser,
    clip_segments,
    clip_words,
    concatenated_permutation_wer,
    diarization_error_rate,
    edit_distance,
    load_ami_words,
    load_rttm,
    normalize_text,
    normalize_tokens,
    run_benchmark,
    run_desktop_pipeline,
    segments_from_words,
    word_error_rate,
)
from pretty_listener.media_import import MediaFileAnalysis
from pretty_listener.models import SpeakerActivity, SpeakerTurn
from pretty_listener.transcription import TimedWordToken, TimedWordTranscript


class TranscriptScoringTest(unittest.TestCase):
    def test_normalization_is_unicode_aware_and_can_remove_fillers(self) -> None:
        text = "  HÉLLO—John’s, _world_! Um... "

        self.assertEqual("héllo john's world um", normalize_text(text))
        self.assertEqual(
            ["héllo", "john's", "world"],
            normalize_tokens(text, drop_fillers=True),
        )

    def test_edit_distance_reports_each_operation(self) -> None:
        substitution = edit_distance(["one"], ["won"])
        deletion = edit_distance(["one"], [])
        insertion = edit_distance([], ["one"])

        self.assertEqual(1, substitution.substitutions)
        self.assertEqual(1, deletion.deletions)
        self.assertEqual(1, insertion.insertions)

    def test_word_error_rate_normalizes_inputs(self) -> None:
        score = word_error_rate("Hello, WORLD!", "hello word")

        self.assertEqual(1, score.substitutions)
        self.assertEqual(2, score.reference_words)
        self.assertEqual(0.5, score.error_rate)

    def test_cpwer_finds_speaker_permutation(self) -> None:
        score = concatenated_permutation_wer(
            {"A": "red apple", "B": "blue sky"},
            {"speaker-1": "blue sky", "speaker-2": "red apple"},
        )

        self.assertEqual(0.0, score.error_rate)
        self.assertEqual(
            {"A": "speaker-2", "B": "speaker-1"},
            score.speaker_mapping,
        )

    def test_cpwer_counts_an_extra_hypothesis_speaker_as_insertions(self) -> None:
        score = concatenated_permutation_wer(
            {"A": "hello"},
            {"one": "hello", "two": "extra words"},
        )

        self.assertEqual(2, score.insertions)
        self.assertEqual(2.0, score.error_rate)


class DiarizationScoringTest(unittest.TestCase):
    def test_der_is_zero_after_optimal_speaker_mapping(self) -> None:
        reference = [
            DiarizationSegment("A", 0.0, 2.0),
            DiarizationSegment("B", 2.0, 4.0),
        ]
        hypothesis = [
            DiarizationSegment("two", 0.0, 2.0),
            DiarizationSegment("one", 2.0, 4.0),
        ]

        score = diarization_error_rate(reference, hypothesis, collar=0.0)

        self.assertEqual(0.0, score.error_rate)
        self.assertEqual({"A": "two", "B": "one"}, score.speaker_mapping)

    def test_der_separates_miss_false_alarm_and_confusion(self) -> None:
        reference = [
            DiarizationSegment("A", 0.0, 2.0),
            DiarizationSegment("B", 2.0, 3.0),
        ]
        hypothesis = [
            DiarizationSegment("x", 0.0, 1.0),
            DiarizationSegment("x", 2.0, 3.0),
            DiarizationSegment("x", 3.0, 4.0),
        ]

        score = diarization_error_rate(
            reference,
            hypothesis,
            collar=0.0,
            evaluation_end=4.0,
        )

        self.assertEqual(1.0, score.missed_speech)
        self.assertEqual(1.0, score.false_alarm)
        self.assertEqual(1.0, score.speaker_confusion)
        self.assertEqual(1.0, score.error_rate)

    def test_der_collar_removes_boundary_errors(self) -> None:
        reference = [
            DiarizationSegment("A", 0.0, 1.0),
            DiarizationSegment("B", 1.0, 2.0),
        ]
        hypothesis = [
            DiarizationSegment("x", 0.0, 1.1),
            DiarizationSegment("y", 1.1, 2.0),
        ]

        strict = diarization_error_rate(reference, hypothesis, collar=0.0)
        collared = diarization_error_rate(reference, hypothesis, collar=0.25)

        self.assertGreater(strict.error_rate or 0.0, 0.0)
        self.assertEqual(0.0, collared.error_rate)

    def test_der_can_ignore_reference_overlap(self) -> None:
        reference = [
            DiarizationSegment("A", 0.0, 2.0),
            DiarizationSegment("B", 1.0, 2.0),
        ]
        hypothesis = [DiarizationSegment("x", 0.0, 2.0)]

        ignored = diarization_error_rate(
            reference,
            hypothesis,
            collar=0.0,
            ignore_overlap=True,
        )
        scored = diarization_error_rate(
            reference,
            hypothesis,
            collar=0.0,
            ignore_overlap=False,
        )

        self.assertEqual(0.0, ignored.error_rate)
        self.assertGreater(scored.error_rate or 0.0, 0.0)


class ReferenceParsingTest(unittest.TestCase):
    def test_loads_ami_word_xml_and_clips_on_word_midpoint(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "ES2002a.A.words.xml").write_text(
                """<?xml version="1.0"?>
                <words>
                  <w starttime="10.0" endtime="10.4">Hello</w>
                  <w starttime="11.8" endtime="12.2">edge</w>
                </words>
                """,
                encoding="utf-8",
            )
            (root / "ES2002a.B.words.xml").write_text(
                """<words><w starttime="10.5" endtime="10.9">there</w></words>""",
                encoding="utf-8",
            )

            words = load_ami_words(root, "ES2002a")
            clipped = clip_words(words, clip_start=10.0, clip_duration=2.0)

        self.assertEqual(["A", "B", "A"], [word.speaker for word in words])
        self.assertEqual(["Hello", "there"], [word.text for word in clipped])
        self.assertEqual(0.0, clipped[0].started_at)

    def test_loads_rttm_filters_recording_and_clips_segments(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "reference.rttm"
            path.write_text(
                "\n".join(
                    [
                        "SPEAKER ES2002a 1 10.0 2.0 <NA> <NA> A <NA> <NA>",
                        "SPEAKER OTHER 1 0.0 5.0 <NA> <NA> Z <NA> <NA>",
                    ]
                ),
                encoding="utf-8",
            )

            segments = load_rttm(path, "ES2002a")
            clipped = clip_segments(segments, clip_start=11.0, clip_duration=2.0)

        self.assertEqual([DiarizationSegment("A", 0.0, 1.0)], clipped)

    def test_segments_from_words_only_joins_nearby_same_speaker_words(self) -> None:
        words = [
            TimedWord("A", 0.0, 0.2, "one"),
            TimedWord("A", 0.4, 0.6, "two"),
            TimedWord("A", 1.5, 1.7, "three"),
        ]

        segments = segments_from_words(words, maximum_gap=0.5)

        self.assertEqual(
            [
                DiarizationSegment("A", 0.0, 0.6),
                DiarizationSegment("A", 1.5, 1.7),
            ],
            segments,
        )


class DesktopBackendBenchmarkTest(unittest.TestCase):
    @staticmethod
    def _pipeline_kwargs() -> dict[str, object]:
        return {
            "diarization_only": True,
            "model_size": "small",
            "device": "cpu",
            "compute_type": "int8",
            "device_index": 0,
            "workers": 1,
            "model_path": None,
        }

    @staticmethod
    def _turn(
        start: float,
        end: float,
        cluster_id: int,
        *,
        backend: str = "pyannote-community-1",
    ) -> SpeakerTurn:
        return SpeakerTurn(
            source="remote",
            started_at=start,
            ended_at=end,
            sample_rate=16_000,
            pcm_bytes=b"",
            local_cluster_id=cluster_id,
            speech_duration=end - start,
            diarization_backend=backend,
            diarization_model_revision=("revision-1" if backend != "legacy" else None),
        )

    def test_cli_defaults_to_legacy_and_accepts_community(self) -> None:
        parser = build_argument_parser()

        legacy = parser.parse_args(["--wav", "clip.wav"])
        community = parser.parse_args(
            ["--wav", "clip.wav", "--diarization-backend", "community"]
        )

        self.assertEqual("legacy", legacy.diarization_backend)
        self.assertEqual("community", community.diarization_backend)

    def test_community_uses_regular_activity_and_bypasses_legacy_coalescer(
        self,
    ) -> None:
        turns = [self._turn(0.0, 0.7, 1), self._turn(0.7, 1.2, 2)]
        analysis = MediaFileAnalysis(
            media_path="clip.wav",
            relative_path="clip.wav",
            duration_seconds=2.0,
            turns=turns,
            warnings=[],
            speaker_activities=[
                SpeakerActivity(
                    0.0,
                    1.0,
                    1,
                    False,
                    "pyannote-community-1",
                    "revision-1",
                ),
                SpeakerActivity(
                    0.6,
                    1.2,
                    2,
                    False,
                    "pyannote-community-1",
                    "revision-1",
                ),
                # Cluster 3 exists only in the overlap-aware regular timeline.
                SpeakerActivity(
                    0.8,
                    0.9,
                    3,
                    False,
                    "pyannote-community-1",
                    "revision-1",
                ),
                SpeakerActivity(
                    0.0,
                    0.7,
                    1,
                    True,
                    "pyannote-community-1",
                    "revision-1",
                ),
                SpeakerActivity(
                    0.7,
                    1.2,
                    2,
                    True,
                    "pyannote-community-1",
                    "revision-1",
                ),
            ],
            diarization_backend="pyannote-community-1",
            diarization_model_revision="revision-1",
        )

        with (
            patch(
                "pretty_listener.media_import.analyze_media_file",
                return_value=analysis,
            ) as analyze,
            patch(
                "pretty_listener.speaker_turns.SpeakerTurnCoalescer.coalesce",
                side_effect=AssertionError("legacy coalescer must not run"),
            ),
        ):
            result = run_desktop_pipeline(
                Path("clip.wav"),
                diarization_backend="community",
                **self._pipeline_kwargs(),
            )

        self.assertEqual("community", analyze.call_args.kwargs["diarization_backend"])
        self.assertEqual("pyannote-community-1", result["diarization_backend"])
        self.assertEqual("revision-1", result["diarization_model_revision"])
        self.assertEqual(3, result["detected_cluster_count"])
        self.assertEqual(
            [
                {"speaker": "cluster:1", "started_at": 0.0, "ended_at": 1.0},
                {"speaker": "cluster:2", "started_at": 0.6, "ended_at": 1.2},
                {"speaker": "cluster:3", "started_at": 0.8, "ended_at": 0.9},
            ],
            result["diarization_segments"],
        )
        self.assertEqual(
            [
                {"speaker": "cluster:1", "started_at": 0.0, "ended_at": 0.7},
                {"speaker": "cluster:2", "started_at": 0.7, "ended_at": 1.2},
            ],
            result["exclusive_diarization_segments"],
        )

    def test_community_fallback_to_legacy_is_a_hard_failure(self) -> None:
        analysis = MediaFileAnalysis(
            media_path="clip.wav",
            relative_path="clip.wav",
            duration_seconds=2.0,
            turns=[],
            warnings=[],
            diarization_backend="legacy",
        )

        with patch(
            "pretty_listener.media_import.analyze_media_file",
            return_value=analysis,
        ):
            with self.assertRaisesRegex(RuntimeError, "fallback is forbidden"):
                run_desktop_pipeline(
                    Path("clip.wav"),
                    diarization_backend="community",
                    **self._pipeline_kwargs(),
                )

    def test_community_recording_mapping_survives_duplicate_repair(self) -> None:
        source = Path("clip.wav").resolve()
        turns = [
            replace(
                self._turn(0.0, 1.0, 1),
                speaker_voiceprint=[1.0, 0.0],
                clustering_voiceprint=[1.0, 0.0, 0.0],
                voiceprint_window_count=3,
                is_confident_voiceprint=True,
                audio_path=str(source),
                audio_start_seconds=0.0,
                audio_end_seconds=1.0,
            ),
            replace(
                self._turn(1.0, 2.0, 2),
                speaker_voiceprint=[0.9999, 0.0001],
                clustering_voiceprint=[0.9999, 0.0001, 0.0],
                voiceprint_window_count=3,
                is_confident_voiceprint=True,
                audio_path=str(source),
                audio_start_seconds=1.0,
                audio_end_seconds=2.0,
            ),
        ]
        activities = [
            SpeakerActivity(
                turn.started_at,
                turn.ended_at,
                int(turn.local_cluster_id),
                exclusive,
                "pyannote-community-1",
                "revision-1",
            )
            for exclusive in (False, True)
            for turn in turns
        ]
        activities.append(
            SpeakerActivity(
                0.4,
                0.6,
                3,
                False,
                "pyannote-community-1",
                "revision-1",
            )
        )
        analysis = MediaFileAnalysis(
            media_path=str(source),
            relative_path=source.name,
            duration_seconds=2.0,
            turns=turns,
            warnings=[],
            speaker_activities=activities,
            diarization_backend="pyannote-community-1",
            diarization_model_revision="revision-1",
        )
        transcript = TimedWordTranscript(
            audio_path=str(source),
            duration_seconds=2.0,
            words=(
                TimedWordToken(0.2, 0.4, " one"),
                TimedWordToken(1.2, 1.4, " two"),
            ),
            recognized_at=1.0,
            language="en",
            language_probability=1.0,
        )
        kwargs = self._pipeline_kwargs()
        kwargs["diarization_only"] = False

        with patch(
            "pretty_listener.media_import.analyze_media_file",
            return_value=analysis,
        ):
            result = run_desktop_pipeline(
                source,
                diarization_backend="community",
                timed_transcript=transcript,
                timed_words_artifact_sha256="a" * 64,
                timed_word_sequence_sha256="b" * 64,
                **kwargs,
            )

        labels = {item["speaker"] for item in result["utterances"]}
        self.assertEqual(3, result["detected_cluster_count"])
        self.assertEqual(2, result["attributed_local_cluster_count"])
        self.assertEqual(2, result["final_speaker_stream_count"])
        self.assertEqual(2, len(labels))
        self.assertEqual(
            2,
            len(set(result["cluster_to_final_speaker"].values())),
        )
        self.assertEqual([], result["authoritative_cluster_collapses"])
        self.assertEqual([], result["unassigned_attributed_local_clusters"])
        self.assertEqual([], result["cluster_assignment_conflicts"])
        self.assertEqual(
            SPEAKER_ASSIGNMENT_POLICY_REVISION,
            result["speaker_assignment_policy_revision"],
        )

    def test_legacy_keeps_coalesced_turn_timeline(self) -> None:
        analysis_turns = [
            self._turn(0.0, 0.5, 1, backend="legacy"),
            self._turn(0.5, 1.0, 2, backend="legacy"),
        ]
        coalesced = [self._turn(0.0, 1.0, 1, backend="legacy")]
        analysis = MediaFileAnalysis(
            media_path="clip.wav",
            relative_path="clip.wav",
            duration_seconds=1.0,
            turns=analysis_turns,
            warnings=[],
            diarization_backend="legacy",
        )

        with (
            patch(
                "pretty_listener.media_import.analyze_media_file",
                return_value=analysis,
            ) as analyze,
            patch(
                "pretty_listener.speaker_turns.SpeakerTurnCoalescer.coalesce",
                return_value=coalesced,
            ) as coalesce,
        ):
            result = run_desktop_pipeline(
                Path("clip.wav"),
                **self._pipeline_kwargs(),
            )

        self.assertEqual("legacy", analyze.call_args.kwargs["diarization_backend"])
        coalesce.assert_called_once()
        self.assertEqual(result["diarization_segments"], [
            {"speaker": "cluster:1", "started_at": 0.0, "ended_at": 1.0}
        ])
        self.assertEqual(
            result["diarization_segments"],
            result["exclusive_diarization_segments"],
        )

    def test_run_benchmark_scores_regular_and_exclusive_timelines_separately(
        self,
    ) -> None:
        pipeline = {
            "duration_seconds": 2.0,
            "diarization_backend": "pyannote-community-1",
            "diarization_model_revision": "revision-1",
            "analysis_turn_count": 2,
            "transcription_turn_count": 2,
            "detected_cluster_count": 2,
            "diarization_segments": [
                {"speaker": "cluster:1", "started_at": 0.0, "ended_at": 2.0},
                {"speaker": "cluster:2", "started_at": 1.0, "ended_at": 2.0},
            ],
            "exclusive_diarization_segments": [
                {"speaker": "cluster:1", "started_at": 0.0, "ended_at": 1.0},
                {"speaker": "cluster:2", "started_at": 1.0, "ended_at": 2.0},
            ],
            "utterances": [],
            "warnings": [],
            "elapsed_seconds": 0.1,
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            wav = root / "clip.wav"
            wav.write_bytes(b"not decoded because pipeline is mocked")
            rttm = root / "reference.rttm"
            rttm.write_text(
                "\n".join(
                    [
                        "SPEAKER TEST 1 0.0 2.0 <NA> <NA> A <NA> <NA>",
                        "SPEAKER TEST 1 1.0 1.0 <NA> <NA> B <NA> <NA>",
                    ]
                ),
                encoding="utf-8",
            )
            args = build_argument_parser().parse_args(
                [
                    "--wav",
                    str(wav),
                    "--rttm",
                    str(rttm),
                    "--meeting-id",
                    "TEST",
                    "--diarization-only",
                    "--diarization-backend",
                    "community",
                    "--collar",
                    "0",
                    "--score-overlap",
                ]
            )

            with patch(
                "pretty_listener.benchmark_ami.run_desktop_pipeline",
                return_value=pipeline,
            ):
                result = run_benchmark(args)

        self.assertEqual(0.0, result["metrics"]["diarization"]["error_rate"])
        self.assertGreater(
            result["metrics"]["exclusive_diarization"]["error_rate"],
            0.0,
        )
        self.assertEqual(
            "community",
            result["settings"]["diarization_backend_requested"],
        )
        self.assertEqual(
            "pyannote-community-1",
            result["settings"]["diarization_backend_actual"],
        )
        self.assertEqual(
            "revision-1",
            result["settings"]["diarization_model_revision"],
        )


if __name__ == "__main__":
    unittest.main()
