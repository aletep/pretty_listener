from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from pretty_listener.benchmark_ami import DiarizationSegment, TimedWord
from pretty_listener.benchmark_context_ab import (
    COMMUNITY_BACKEND,
    CONTEXT_MODES,
    DEFAULT_COMMUNITY_REVISION,
    SPEAKER_ASSIGNMENT_POLICY_REVISION,
    ContextBenchmarkError,
    _BenchmarkDecodeProfileModel,
    _ClipContext,
    _asr_runtime_provenance,
    _run_mode,
    aggregate_context_runs,
    align_tokens,
    boundary_deletion_metrics,
    build_parser,
    build_summary,
    count_boundary_duplicates,
    evaluate_acceptance,
    expand_reference_tokens,
    markdown_report,
    prepare_context_plan,
    reference_aware_boundary_duplicates,
    regional_error_counts,
    run_context_plan,
)


def _edit(
    substitutions: int,
    deletions: int,
    insertions: int,
    reference_words: int = 100,
) -> dict[str, object]:
    errors = substitutions + deletions + insertions
    return {
        "substitutions": substitutions,
        "deletions": deletions,
        "insertions": insertions,
        "reference_words": reference_words,
        "hypothesis_words": reference_words - deletions + insertions,
        "errors": errors,
        "error_rate": errors / reference_words if reference_words else 0.0,
    }


def _der(rate: float) -> dict[str, object]:
    return {
        "missed_speech": rate * 100.0,
        "false_alarm": 0.0,
        "speaker_confusion": 0.0,
        "reference_speaker_time": 100.0,
        "scored_time": 100.0,
        "error_time": rate * 100.0,
        "error_rate": rate,
    }


def _run(mode: str, clip: str, *, errors: int, deletions: int, elapsed: float):
    edit = _edit(errors - deletions, deletions, 0)
    boundary = {
        band: {
            "band_seconds": float(band),
            "reference_words": 10,
            "deletions": 2,
            "deletion_rate": 0.2,
        }
        for band in ("0.25", "0.5", "1")
    }
    return {
        "status": "ok",
        "mode_id": mode,
        "clip_id": clip,
        "duration_seconds": 100.0,
        "metrics": {
            "wer": edit,
            "wer_without_fillers": edit,
            "cpwer": edit,
            "ui_diarization": _der(0.10),
            "duplicates": {"count": 0, "hypothesis_words": 100, "rate": 0.0},
            "regional_errors": {
                "solo": edit,
                "overlap": _edit(0, 0, 0, 0),
                "unknown": _edit(0, 0, 0, 0),
            },
            "boundary_deletions": {
                "speaker_turns": boundary,
                "decode_cores": boundary,
            },
        },
        "timing": {
            "elapsed_seconds": elapsed,
            "decoded_seconds": 100.0,
            "peak_rss_mb": 512.0,
        },
    }


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _runner_args(
    panel_root: Path,
    community_root: Path,
    output_root: Path,
    *,
    modes: str = "whole_file",
    repeats: int = 1,
) -> argparse.Namespace:
    return argparse.Namespace(
        panel_root=str(panel_root),
        community_results_root=str(community_root),
        output_root=str(output_root),
        expected_count=1,
        repeats=repeats,
        modes=modes,
        model="turbo",
        device="cpu",
        compute_type="int8",
        device_index=0,
        model_path=None,
        language=None,
        condition_on_previous_text="unchanged",
        collar=0.25,
        score_overlap=False,
        community_revision=DEFAULT_COMMUNITY_REVISION,
        retry_errors=False,
        max_runs=None,
        prepare_only=False,
    )


def _runner_fixture(root: Path) -> tuple[Path, Path, Path]:
    panel_root = root / "panel"
    community_root = root / "community"
    output_root = root / "output"
    wav_path = panel_root / "audio" / "clip.wav"
    words_path = panel_root / "words" / "M.A.words.xml"
    rttm_path = panel_root / "rttm" / "M.rttm"
    wav_path.parent.mkdir(parents=True)
    words_path.parent.mkdir()
    rttm_path.parent.mkdir()
    # The provenance layer only hashes the WAV; decoding is mocked by these tests.
    wav_path.write_bytes(b"synthetic-wave-v1")
    words_path.write_text(
        '<words><w starttime="0.1" endtime="0.3">hello</w></words>',
        encoding="utf-8",
    )
    rttm_path.write_text(
        "SPEAKER M 1 0.0 1.0 <NA> <NA> A <NA> <NA>\n",
        encoding="utf-8",
    )
    _write_json(
        panel_root / "MANIFEST.json",
        {
            "dataset": "synthetic-context-runner",
            "clips": [
                {
                    "meeting_id": "M",
                    "audio_file": "audio/clip.wav",
                    "words_directory": "words",
                    "rttm_file": "rttm/M.rttm",
                    "benchmark_arguments": {
                        "reference_offset": 0.0,
                        "rttm_recording_id": "M",
                        "rttm_offset": 0.0,
                    },
                }
            ],
        },
    )
    segment = {"speaker": "cluster:0", "started_at": 0.0, "ended_at": 1.0}
    _write_json(
        community_root / "results" / "community" / "clip.json",
        {
            "inputs": {"wav_sha256": _sha256(wav_path)},
            "pipeline": {
                "duration_seconds": 1.0,
                "diarization_backend": COMMUNITY_BACKEND,
                "diarization_model_revision": DEFAULT_COMMUNITY_REVISION,
                "speaker_assignment_policy_revision": (
                    SPEAKER_ASSIGNMENT_POLICY_REVISION
                ),
                "authoritative_cluster_collapses": [],
                "unassigned_attributed_local_clusters": [],
                "cluster_assignment_conflicts": [],
                "diarization_segments": [segment],
                "exclusive_diarization_segments": [segment],
                "transcription_turn_count": 1,
            },
        },
    )
    return panel_root, community_root, output_root


class ContextMetricsTest(unittest.TestCase):
    def test_runtime_measurement_excludes_reference_scoring(self) -> None:
        context = _ClipContext(
            clip_id="clip",
            meeting_id="meeting",
            wav_path=Path("/unused.wav"),
            duration_seconds=10.0,
            reference_words=(),
            reference_segments=(),
            regular_segments=(),
            exclusive_segments=(),
            turns=(),
            provenance={},
        )
        transcript = types.SimpleNamespace(words=())

        def slow_score(**kwargs):  # type: ignore[no-untyped-def]
            time.sleep(0.05)
            return {}

        with (
            mock.patch(
                "pretty_listener.transcription.decode_timed_media",
                return_value=transcript,
            ),
            mock.patch(
                "pretty_listener.transcription.attribute_timed_media",
                return_value=[],
            ),
            mock.patch(
                "pretty_listener.benchmark_context_ab.score_hypothesis",
                side_effect=slow_score,
            ),
        ):
            result = _run_mode(
                context,
                next(mode for mode in CONTEXT_MODES if mode.id == "whole_file"),
                object(),
                collar_seconds=0.25,
                score_overlap=False,
            )

        timing = result["timing"]
        self.assertLess(timing["elapsed_seconds"], 0.04)
        self.assertGreaterEqual(timing["scoring_seconds"], 0.045)

    def test_mode_matrix_contains_requested_controls_and_candidates(self) -> None:
        self.assertEqual(
            [
                "exact_turns",
                "turn_padding_1_5",
                "chunks_29_0_5",
                "chunks_28_1",
                "chunks_27_5_1_25",
                "whole_file",
            ],
            [mode.id for mode in CONTEXT_MODES],
        )
        self.assertEqual(3, sum(mode.deploy_candidate for mode in CONTEXT_MODES))

    def test_alignment_and_regions_retain_deletion_location(self) -> None:
        reference = [
            TimedWord("A", 0.0, 0.2, "one"),
            TimedWord("A", 1.0, 1.2, "two"),
            TimedWord("B", 1.0, 1.2, "three"),
        ]
        tokens = expand_reference_tokens(reference)
        steps = align_tokens([item.text for item in tokens], ["one", "three"])
        regions = regional_error_counts(
            tokens,
            ["one", "three"],
            [
                DiarizationSegment("A", 0.0, 2.0),
                DiarizationSegment("B", 0.9, 1.5),
            ],
        )

        self.assertEqual("deletion", steps[1].operation)
        self.assertEqual(1, regions["overlap"]["deletions"])
        self.assertEqual(0, regions["solo"]["deletions"])

    def test_boundary_deletion_and_duplicate_diagnostics(self) -> None:
        words = [
            TimedWord("A", 0.0, 0.2, "alpha"),
            TimedWord("A", 0.9, 1.1, "beta"),
            TimedWord("B", 2.0, 2.2, "gamma"),
        ]
        metrics = boundary_deletion_metrics(
            expand_reference_tokens(words),
            ["alpha", "gamma"],
            [1.0],
            bands=[0.2],
        )

        self.assertEqual(1, metrics["0.2"]["reference_words"])
        self.assertEqual(1, metrics["0.2"]["deletions"])
        self.assertEqual(2, count_boundary_duplicates(["one two", "one two next"]))

        legitimate = reference_aware_boundary_duplicates(
            ["no", "no"], ["no", "no"]
        )
        inserted = reference_aware_boundary_duplicates(["no"], ["no", "no"])
        self.assertEqual(1, legitimate["raw_candidate_count"])
        self.assertEqual(0, legitimate["count"])
        self.assertEqual(1, inserted["count"])


class ContextRunnerProvenanceTest(unittest.TestCase):
    def test_decode_profile_defaults_and_explicit_cli_values(self) -> None:
        parser = build_parser()
        required = [
            "--panel-root",
            "/panel",
            "--community-results-root",
            "/community",
            "--output-root",
            "/output",
        ]

        defaults = parser.parse_args(required)
        explicit = parser.parse_args(
            required
            + [
                "--language",
                "en",
                "--condition-on-previous-text",
                "false",
            ]
        )
        automatic = parser.parse_args(required + ["--language", "auto"])

        self.assertIsNone(defaults.language)
        self.assertEqual("unchanged", defaults.condition_on_previous_text)
        self.assertEqual("en", explicit.language)
        self.assertEqual("false", explicit.condition_on_previous_text)
        self.assertIsNone(automatic.language)

    def test_decode_profile_wrapper_overrides_only_requested_values(self) -> None:
        calls: list[dict[str, object]] = []

        class Model:
            marker = "delegate-attribute"

            def transcribe(self, path: str, **kwargs: object) -> object:
                calls.append({"path": path, **kwargs})
                return "segments", "info"

        delegate = Model()
        explicit = _BenchmarkDecodeProfileModel(
            delegate,
            language="en",
            condition_on_previous_text="false",
        )
        unchanged = _BenchmarkDecodeProfileModel(
            delegate,
            language=None,
            condition_on_previous_text="unchanged",
        )

        self.assertEqual(
            ("segments", "info"),
            explicit.transcribe(
                "clip.wav",
                language=None,
                condition_on_previous_text=True,
                beam_size=5,
            ),
        )
        unchanged.transcribe(
            "clip.wav",
            language=None,
            condition_on_previous_text=True,
        )

        self.assertEqual("en", calls[0]["language"])
        self.assertFalse(calls[0]["condition_on_previous_text"])
        self.assertEqual(5, calls[0]["beam_size"])
        self.assertIsNone(calls[1]["language"])
        self.assertTrue(calls[1]["condition_on_previous_text"])
        self.assertEqual("delegate-attribute", explicit.marker)

    def test_plan_pins_decode_profile_in_settings_and_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            panel_root, community_root, output_root = _runner_fixture(
                Path(temp_dir)
            )
            args = _runner_args(panel_root, community_root, output_root)
            args.language = "en"
            args.condition_on_previous_text = "false"

            plan = prepare_context_plan(args)

            self.assertEqual("en", plan["settings"]["language"])
            self.assertEqual(
                "false", plan["settings"]["condition_on_previous_text"]
            )
            self.assertEqual(
                {
                    "language": "en",
                    "condition_on_previous_text": "false",
                },
                plan["asr_runtime_provenance"]["decode_profile"],
            )

    def test_existing_plan_rejects_internal_tampering(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            panel_root, community_root, output_root = _runner_fixture(
                Path(temp_dir)
            )
            args = _runner_args(panel_root, community_root, output_root)
            prepare_context_plan(args)
            plan_path = output_root / "CONTEXT_AB_PLAN.json"
            saved = json.loads(plan_path.read_text(encoding="utf-8"))
            saved["settings"]["compute_type"] = "float32"
            _write_json(plan_path, saved)

            with self.assertRaisesRegex(
                ContextBenchmarkError, "checksum mismatch"
            ):
                prepare_context_plan(args)

    def test_duplicate_modes_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            panel_root, community_root, output_root = _runner_fixture(
                Path(temp_dir)
            )
            args = _runner_args(
                panel_root,
                community_root,
                output_root,
                modes="whole_file,whole_file",
            )

            with self.assertRaisesRegex(ContextBenchmarkError, "Duplicate modes"):
                prepare_context_plan(args)

    def test_runtime_provenance_is_pinned_and_validated_on_resume(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            panel_root, community_root, output_root = _runner_fixture(
                Path(temp_dir)
            )
            args = _runner_args(panel_root, community_root, output_root)
            first_runtime = {
                "faster_whisper_version": "1.2.1",
                "ctranslate2_version": "4.8.1",
                "model_artifact": {
                    "snapshot_revision": "abc",
                    "resolved_path": "/cache/snapshots/abc",
                    "snapshot_manifest_sha256": "111",
                },
            }
            with mock.patch(
                "pretty_listener.benchmark_context_ab._asr_runtime_provenance",
                return_value=first_runtime,
            ):
                plan = prepare_context_plan(args)
            self.assertEqual(first_runtime, plan["asr_runtime_provenance"])

            changed_runtime = {
                **first_runtime,
                "ctranslate2_version": "4.9.0",
            }
            with (
                mock.patch(
                    "pretty_listener.benchmark_context_ab._asr_runtime_provenance",
                    return_value=changed_runtime,
                ),
                self.assertRaisesRegex(ContextBenchmarkError, "Existing plan differs"),
            ):
                prepare_context_plan(args)

    def test_offline_model_snapshot_path_revision_and_hash_are_recorded(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            cache_root = Path(temp_dir) / "hub"
            repository = cache_root / "models--owner--turbo"
            snapshot = repository / "snapshots" / "revision-123"
            snapshot.mkdir(parents=True)
            (repository / "refs").mkdir()
            (repository / "refs" / "main").write_text(
                "revision-123", encoding="utf-8"
            )
            (snapshot / "config.json").write_text("{}", encoding="utf-8")
            (snapshot / "model.bin").write_bytes(b"model-v1")

            with (
                mock.patch(
                    "pretty_listener.benchmark_context_ab._huggingface_cache_root",
                    return_value=cache_root,
                ),
                mock.patch(
                    "pretty_listener.benchmark_context_ab._faster_whisper_repo_id",
                    return_value="owner/turbo",
                ),
            ):
                runtime = _asr_runtime_provenance(
                    requested_model="turbo", model_path=None
                )

            artifact = runtime["model_artifact"]
            self.assertEqual("revision-123", artifact["snapshot_revision"])
            self.assertEqual(str(snapshot.resolve()), artifact["resolved_path"])
            self.assertRegex(artifact["snapshot_manifest_sha256"], r"^[0-9a-f]{64}$")
            self.assertFalse(runtime["network_used_for_resolution"])

    def test_prepared_plan_rejects_changed_wav_before_decode(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            panel_root, community_root, output_root = _runner_fixture(
                Path(temp_dir)
            )
            args = _runner_args(panel_root, community_root, output_root)
            plan = prepare_context_plan(args)
            (panel_root / "audio" / "clip.wav").write_bytes(
                b"synthetic-wave-v2"
            )

            with (
                mock.patch(
                    "pretty_listener.transcription._load_model",
                    return_value=object(),
                ),
                mock.patch(
                    "pretty_listener.benchmark_context_ab._run_mode"
                ) as decode,
            ):
                with self.assertRaisesRegex(
                    ContextBenchmarkError,
                    "(audio checksum mismatch|audio input changed)",
                ):
                    run_context_plan(args, plan)

            decode.assert_not_called()
            self.assertFalse((output_root / "results").exists())

    def test_prepared_plan_rejects_changed_community_timeline_before_decode(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            panel_root, community_root, output_root = _runner_fixture(
                Path(temp_dir)
            )
            args = _runner_args(panel_root, community_root, output_root)
            plan = prepare_context_plan(args)
            timeline_path = (
                community_root / "results" / "community" / "clip.json"
            )
            timeline_path.write_text(
                timeline_path.read_text(encoding="utf-8") + "\n",
                encoding="utf-8",
            )

            with (
                mock.patch(
                    "pretty_listener.transcription._load_model",
                    return_value=object(),
                ),
                mock.patch(
                    "pretty_listener.benchmark_context_ab._run_mode"
                ) as decode,
            ):
                with self.assertRaisesRegex(
                    ContextBenchmarkError,
                    "Community timeline changed",
                ):
                    run_context_plan(args, plan)

            decode.assert_not_called()
            self.assertFalse((output_root / "results").exists())

    def test_receipts_resume_without_decode_and_keep_paired_seed_metadata(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            panel_root, community_root, output_root = _runner_fixture(
                Path(temp_dir)
            )
            args = _runner_args(
                panel_root,
                community_root,
                output_root,
                modes="exact_turns,chunks_28_1",
                repeats=2,
            )
            plan = prepare_context_plan(args)

            def outcome(  # type: ignore[no-untyped-def]
                context, mode, *_args, **_kwargs
            ):
                if mode.id == "exact_turns":
                    return _run(
                        mode.id,
                        context.clip_id,
                        errors=30,
                        deletions=20,
                        elapsed=50.0,
                    )
                return _run(
                    mode.id,
                    context.clip_id,
                    errors=25,
                    deletions=17,
                    elapsed=54.0,
                )

            def seed_metadata(seed: int) -> dict[str, object]:
                return {
                    "value": seed,
                    "applied": True,
                    "ctranslate2_version": "test",
                }

            with (
                mock.patch(
                    "pretty_listener.transcription._load_model",
                    return_value=object(),
                ) as load_model,
                mock.patch(
                    "pretty_listener.benchmark_context_ab._set_decode_seed",
                    side_effect=seed_metadata,
                ) as set_seed,
                mock.patch(
                    "pretty_listener.benchmark_context_ab._run_mode",
                    side_effect=outcome,
                ) as decode,
            ):
                receipts = run_context_plan(args, plan)

            load_model.assert_called_once()
            expected_model_path = plan["asr_runtime_provenance"][
                "model_artifact"
            ].get("resolved_path")
            self.assertEqual(
                expected_model_path,
                load_model.call_args.kwargs["model_path"],
            )
            self.assertEqual(4, decode.call_count)
            self.assertIsInstance(
                decode.call_args.args[2], _BenchmarkDecodeProfileModel
            )
            self.assertEqual(
                [mock.call(0), mock.call(0), mock.call(1), mock.call(1)],
                set_seed.call_args_list,
            )
            self.assertEqual(4, len(receipts))
            self.assertEqual(
                {
                    (int(receipt["repeat"]), str(receipt["mode_id"])): int(
                        receipt["random_seed"]["value"]  # type: ignore[index]
                    )
                    for receipt in receipts
                },
                {
                    (1, "exact_turns"): 0,
                    (1, "chunks_28_1"): 0,
                    (2, "exact_turns"): 1,
                    (2, "chunks_28_1"): 1,
                },
            )

            with (
                mock.patch(
                    "pretty_listener.transcription._load_model"
                ) as resumed_load_model,
                mock.patch(
                    "pretty_listener.benchmark_context_ab._set_decode_seed"
                ) as resumed_set_seed,
                mock.patch(
                    "pretty_listener.benchmark_context_ab._run_mode"
                ) as resumed_decode,
            ):
                resumed = run_context_plan(args, plan)

            resumed_load_model.assert_not_called()
            resumed_set_seed.assert_not_called()
            resumed_decode.assert_not_called()
            self.assertEqual(receipts, resumed)

            summary = build_summary(plan, resumed)
            report = markdown_report(summary)
            self.assertTrue(summary["complete"])
            self.assertEqual(4, summary["expected_runs"])
            self.assertEqual(4, summary["successful_runs"])
            self.assertIn("runs: **4/4**", report)
            self.assertIn("Current exact speaker turns", report)
            self.assertIn("28 s core + 1 s context", report)


class ContextAcceptanceTest(unittest.TestCase):
    def test_failed_diagnostic_does_not_suppress_complete_candidate_gates(
        self,
    ) -> None:
        requested = [
            next(mode for mode in CONTEXT_MODES if mode.id == mode_id).to_dict()
            for mode_id in ("exact_turns", "chunks_28_1", "whole_file")
        ]
        plan = {
            "plan_sha256": "synthetic-plan",
            "modes": requested,
            "items": [{"clip_id": "a"}],
            "repeats": 1,
            "asr_runtime_provenance": {
                "faster_whisper_version": "test",
                "ctranslate2_version": "test",
                "model_artifact": {},
            },
        }
        baseline = _run(
            "exact_turns", "a", errors=30, deletions=20, elapsed=50.0
        )
        baseline["repeat"] = 1
        candidate = _run(
            "chunks_28_1", "a", errors=25, deletions=17, elapsed=54.0
        )
        candidate["repeat"] = 1
        diagnostic_error = {
            "status": "error",
            "mode_id": "whole_file",
            "clip_id": "a",
            "repeat": 1,
            "error": {
                "type": "WordTimestampsUnavailable",
                "message": "no word timestamps",
            },
        }

        summary = build_summary(
            plan, [baseline, candidate, diagnostic_error]
        )
        report = markdown_report(summary)

        self.assertFalse(summary["complete"])
        self.assertTrue(summary["mode_status"]["exact_turns"]["complete"])
        self.assertTrue(summary["mode_status"]["chunks_28_1"]["complete"])
        self.assertFalse(summary["mode_status"]["whole_file"]["complete"])
        self.assertEqual(
            "chunks_28_1", summary["acceptance"]["selected_mode"]
        )
        self.assertEqual(1, summary["failed_runs"])
        self.assertEqual("whole_file", summary["failed_run_details"][0]["mode_id"])
        self.assertIn("| Whole-file control | 0 | 1 | 1 | no |", report)
        self.assertIn("WordTimestampsUnavailable", report)
        self.assertIn("Selected mode: **chunks_28_1**", report)

    def test_aggregate_is_micro_and_acceptance_applies_all_gates(self) -> None:
        runs = [
            _run("exact_turns", "a", errors=30, deletions=20, elapsed=50.0),
            _run("exact_turns", "b", errors=30, deletions=20, elapsed=50.0),
            _run("chunks_28_1", "a", errors=25, deletions=17, elapsed=54.0),
            _run("chunks_28_1", "b", errors=25, deletions=17, elapsed=54.0),
        ]

        aggregate = aggregate_context_runs(runs)
        decision = evaluate_acceptance(aggregate)

        self.assertEqual(0.30, aggregate["exact_turns"]["wer"]["error_rate"])
        self.assertTrue(decision["candidates"]["chunks_28_1"]["accepted"])
        self.assertEqual("chunks_28_1", decision["selected_mode"])

    def test_slow_candidate_is_rejected_even_when_wer_improves(self) -> None:
        aggregate = aggregate_context_runs(
            [
                _run("exact_turns", "a", errors=30, deletions=20, elapsed=50.0),
                _run("chunks_28_1", "a", errors=20, deletions=15, elapsed=60.0),
            ]
        )

        decision = evaluate_acceptance(aggregate)

        gates = decision["candidates"]["chunks_28_1"]["gates"]
        self.assertFalse(gates["slowdown_within_limit"])
        self.assertIsNone(decision["selected_mode"])


if __name__ == "__main__":
    unittest.main()
