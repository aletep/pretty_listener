from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

from pretty_listener.benchmark_ami_ab import (
    COMMUNITY_BACKEND,
    COMMUNITY_REVISION,
    HarnessError,
    SPEAKER_ASSIGNMENT_POLICY_REVISION,
    compare_plan,
    prepare_plan,
    run_plan,
)


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _json_sha(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()


def _edit(errors: int, *, speakers: int | None = None) -> dict[str, object]:
    value: dict[str, object] = {
        "substitutions": errors,
        "deletions": 0,
        "insertions": 0,
        "reference_words": 10,
        "hypothesis_words": 10,
        "errors": errors,
        "error_rate": errors / 10,
    }
    if speakers is not None:
        value.update(reference_speakers=2, hypothesis_speakers=speakers)
    return value


def _der(error: float) -> dict[str, object]:
    return {
        "missed_speech": error,
        "false_alarm": 0.0,
        "speaker_confusion": 0.0,
        "reference_speaker_time": 10.0,
        "scored_time": 10.0,
        "error_time": error,
        "error_rate": error / 10.0,
    }


class AmiAbHarnessTest(unittest.TestCase):
    def _fixture(self, root: Path) -> tuple[Path, Path, Path, dict[str, object]]:
        baseline = root / "baseline"
        output = root / "community"
        (baseline / "audio").mkdir(parents=True)
        (baseline / "words").mkdir()
        (baseline / "rttm").mkdir()
        (baseline / "audio" / "clip.wav").write_bytes(b"wav")
        (baseline / "words" / "M.A.words.xml").write_text("<words/>", encoding="utf-8")
        (baseline / "rttm" / "M.rttm").write_text("reference", encoding="utf-8")
        manifest = {
            "dataset": "synthetic",
            "clips": [
                {
                    "audio_file": "audio/clip.wav",
                    "words_directory": "words",
                    "rttm_file": "rttm/M.rttm",
                    "overlap_speech_ratio": 0.2,
                    "benchmark_arguments": {"meeting_id": "M"},
                }
            ],
        }
        _write_json(baseline / "MANIFEST.json", manifest)
        result: dict[str, object] = {
            "schema_version": 1,
            "meeting_id": "M",
            "inputs": {
                "wav": str((baseline / "audio" / "clip.wav").resolve()),
                "wav_sha256": _sha(baseline / "audio" / "clip.wav"),
                "ami_word_files": {
                    str((baseline / "words" / "M.A.words.xml").resolve()): _sha(
                        baseline / "words" / "M.A.words.xml"
                    )
                },
                "rttm": str((baseline / "rttm" / "M.rttm").resolve()),
                "rttm_sha256": _sha(baseline / "rttm" / "M.rttm"),
                "rttm_recording_id": "M",
                "rttm_offset_seconds": 0.0,
                "reference_offset_seconds": 0.0,
                "diarization_reference": "rttm",
            },
            "settings": {
                "diarization_only": False,
                "model": "turbo",
                "device": "cpu",
                "compute_type": "int8",
                "device_index": 0,
                "workers": 1,
                "model_path": None,
                "der_collar_seconds": 0.25,
                "der_ignore_overlap": True,
            },
            "reference": {
                "word_count": 10,
                "timed_word_count": 10,
                "speaker_count": 2,
                "diarization_segment_count": 2,
            },
            "pipeline": {
                "duration_seconds": 10.0,
                "elapsed_seconds": 5.0,
                "detected_cluster_count": 1,
                "diarization_segments": [],
                "utterances": [
                    {"speaker": "speaker:1", "text": "one two"},
                ],
            },
            "metrics": {
                "wer": _edit(2),
                "wer_without_fillers": _edit(2),
                "cpwer": _edit(5, speakers=1),
                "diarization": _der(4.0),
                "ui_diarization": _der(3.0),
            },
        }
        _write_json(baseline / "results" / "clip.json", result)
        _write_json(
            baseline / "aggregate.json",
            {"complete": True, "completed_recordings": 1},
        )
        pinned = [
            "MANIFEST.json",
            "audio/clip.wav",
            "words/M.A.words.xml",
            "rttm/M.rttm",
        ]
        (baseline / "SHA256SUMS").write_text(
            "".join(f"{_sha(baseline / relative)}  {relative}\n" for relative in pinned),
            encoding="utf-8",
        )
        benchmark = root / "benchmark_ami.py"
        benchmark.write_text("# synthetic benchmark\n", encoding="utf-8")
        for name in (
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
        ):
            (root / name).write_text(f"# synthetic {name}\n", encoding="utf-8")
        return baseline, output, benchmark, result

    def test_prepare_keeps_baseline_immutable_and_pins_safe_command(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            baseline, output, benchmark, _ = self._fixture(Path(temp_dir))
            before = _sha(baseline / "aggregate.json")

            plan = prepare_plan(
                baseline,
                output,
                expected_count=1,
                benchmark_script=benchmark,
                python=Path(sys.executable),
            )

            arguments = plan["items"][0]["invocation"]["arguments"]
            self.assertEqual(before, _sha(baseline / "aggregate.json"))
            self.assertEqual(4, plan["schema_version"])
            self.assertNotIn("--diarization-backend", arguments)
            self.assertEqual("1", arguments[arguments.index("--workers") + 1])
            self.assertIn("timed_words_artifact", plan["items"][0])
            self.assertIn("legacy_result", plan["items"][0])
            self.assertEqual(
                SPEAKER_ASSIGNMENT_POLICY_REVISION,
                plan["expected_speaker_assignment_policy_revision"],
            )
            self.assertEqual(16, len(plan["runtime_source_inventory"]))
            self.assertEqual(
                _json_sha(plan["runtime_source_inventory"]),
                plan["runtime_source_inventory_sha256"],
            )
            self.assertTrue(str(plan["items"][0]["community_result"]).startswith(str(output)))

    def test_compare_reports_paired_metrics_and_exact_wer(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            baseline, output, benchmark, legacy = self._fixture(Path(temp_dir))
            plan = prepare_plan(
                baseline,
                output,
                expected_count=1,
                benchmark_script=benchmark,
                python=Path(sys.executable),
            )
            words = [[0.0, 0.2, " one"], [0.3, 0.5, " two"]]
            sequence_sha = _json_sha(words)
            artifact = {
                "schema_version": 1,
                "source": {
                    "wav": legacy["inputs"]["wav"],
                    "wav_sha256": legacy["inputs"]["wav_sha256"],
                    "duration_seconds": 10.0,
                },
                "settings": {
                    "model": "turbo",
                    "device": "cpu",
                    "compute_type": "int8",
                    "device_index": 0,
                    "model_path": None,
                },
                "transcript": {
                    "schema_version": 1,
                    "audio_path": legacy["inputs"]["wav"],
                    "duration_seconds": 10.0,
                    "recognized_at": 1.0,
                    "language": "en",
                    "language_probability": 1.0,
                    "words": [
                        {"started_at": row[0], "ended_at": row[1], "text": row[2]}
                        for row in words
                    ],
                },
                "word_sequence_sha256": sequence_sha,
            }
            artifact_path = Path(plan["items"][0]["timed_words_artifact"])
            _write_json(artifact_path, artifact)
            artifact_sha = _sha(artifact_path)

            paired_legacy = deepcopy(legacy)
            paired_legacy["settings"].update(
                diarization_backend_requested="legacy",
                diarization_backend_actual="legacy",
                diarization_model_revision="speaker-turn-analyzer-v1",
            )
            paired_legacy["pipeline"].update(
                diarization_backend="legacy",
                diarization_model_revision="speaker-turn-analyzer-v1",
                exclusive_diarization_segments=[],
                timed_words_artifact_sha256=artifact_sha,
                timed_word_sequence_sha256=sequence_sha,
                timed_word_count=2,
            )
            paired_legacy["metrics"]["exclusive_diarization"] = deepcopy(
                paired_legacy["metrics"]["diarization"]
            )
            _write_json(Path(plan["items"][0]["legacy_result"]), paired_legacy)

            community = deepcopy(paired_legacy)
            community["settings"].update(
                diarization_backend_requested="community",
                diarization_backend_actual=COMMUNITY_BACKEND,
                diarization_model_revision=COMMUNITY_REVISION,
            )
            community["pipeline"].update(
                diarization_backend=COMMUNITY_BACKEND,
                diarization_model_revision=COMMUNITY_REVISION,
                exclusive_diarization_segments=[],
                detected_cluster_count=3,
                diarization_segments=[
                    {"speaker": "cluster:1", "started_at": 0.0, "ended_at": 5.0},
                    {"speaker": "cluster:2", "started_at": 5.0, "ended_at": 10.0},
                    {"speaker": "cluster:3", "started_at": 4.0, "ended_at": 6.0},
                ],
                speaker_assignment_policy_revision=(
                    SPEAKER_ASSIGNMENT_POLICY_REVISION
                ),
                attributed_local_cluster_count=2,
                final_speaker_stream_count=2,
                cluster_to_final_speaker={
                    "1": "speaker:1",
                    "2": "speaker:2",
                },
                authoritative_cluster_collapses=[],
                unassigned_attributed_local_clusters=[],
                cluster_assignment_conflicts=[],
                utterances=[
                    {"speaker": "speaker:1", "text": "one"},
                    {"speaker": "speaker:2", "text": "two"},
                ],
            )
            community["metrics"]["diarization"] = _der(2.0)
            community["metrics"]["exclusive_diarization"] = _der(1.0)
            community["metrics"]["ui_diarization"] = _der(2.0)
            community["metrics"]["cpwer"] = _edit(3, speakers=2)
            _write_json(Path(plan["items"][0]["community_result"]), community)

            report = compare_plan(output, bootstrap_repetitions=100)

            self.assertTrue(report["isolated_diarization_ab_valid"])
            self.assertAlmostEqual(-0.2, report["metrics"]["primary_regular_der"]["micro"]["delta"])
            self.assertEqual(1, report["metrics"]["cpwer"]["win_tie_loss"]["wins"])
            for key in ("wer", "wer_without_fillers"):
                self.assertEqual(0.2, report["metrics"][key]["micro"]["baseline"])
                self.assertEqual(0.2, report["metrics"][key]["micro"]["community"])
                self.assertEqual(0.2, report["metrics"][key]["macro"]["baseline"])
                self.assertEqual(0.2, report["metrics"][key]["macro"]["community"])
                self.assertEqual(
                    {"wins": 0, "ties": 1, "losses": 0,
                     "definition": "Community is a win when its error rate is lower"},
                    report["metrics"][key]["win_tie_loss"],
                )
                self.assertTrue(
                    report["metrics"][key]["invariant_across_backends"]
                )
            self.assertEqual(1, report["speaker_counts"]["community"]["cpwer_streams"]["exact"])
            self.assertEqual(
                {"detected_clusters": 3, "attributed_clusters": 2, "final_streams": 2},
                {
                    key: report["per_file"][0]["community_assignment"][key]
                    for key in (
                        "detected_clusters",
                        "attributed_clusters",
                        "final_streams",
                    )
                },
            )
            self.assertTrue((output / "comparison.json").is_file())
            self.assertTrue((output / "COMPARISON.md").is_file())
            self.assertEqual(
                plan["runtime_source_inventory_sha256"],
                report["runtime_source_inventory_sha256"],
            )
            markdown = (output / "COMPARISON.md").read_text(encoding="utf-8")
            self.assertIn("| WER | 20.00% | 20.00% | +0.00 pp", markdown)
            self.assertIn("| WER without fillers | 20.00% | 20.00%", markdown)
            self.assertEqual(
                SPEAKER_ASSIGNMENT_POLICY_REVISION,
                report["speaker_assignment_policy_revision"],
            )

            miscounted = deepcopy(community)
            miscounted["pipeline"]["detected_cluster_count"] = 2
            _write_json(Path(plan["items"][0]["community_result"]), miscounted)
            with self.assertRaisesRegex(HarnessError, "regular Community timeline"):
                compare_plan(output, bootstrap_repetitions=1)

            outdated = deepcopy(community)
            outdated["pipeline"].pop("speaker_assignment_policy_revision")
            _write_json(Path(plan["items"][0]["community_result"]), outdated)
            with self.assertRaisesRegex(HarnessError, "policy revision"):
                compare_plan(output, bootstrap_repetitions=1)

            collapsed = deepcopy(community)
            collapsed["pipeline"]["cluster_to_final_speaker"]["2"] = "speaker:1"
            collapsed["pipeline"]["authoritative_cluster_collapses"] = [
                {"speaker": "speaker:1", "local_cluster_ids": [1, 2]}
            ]
            _write_json(Path(plan["items"][0]["community_result"]), collapsed)
            with self.assertRaisesRegex(HarnessError, "collapse"):
                compare_plan(output, bootstrap_repetitions=1)

    def test_run_and_compare_reject_changed_runtime_source(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            baseline, output, benchmark, _ = self._fixture(Path(temp_dir))
            prepare_plan(
                baseline,
                output,
                expected_count=1,
                benchmark_script=benchmark,
                python=Path(sys.executable),
            )
            (benchmark.parent / "storage.py").write_text(
                "# changed after plan preparation\n",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(HarnessError, "runtime source inventory changed"):
                run_plan(output, dry_run=True)
            with self.assertRaisesRegex(HarnessError, "runtime source inventory changed"):
                compare_plan(output, bootstrap_repetitions=1)


if __name__ == "__main__":
    unittest.main()
