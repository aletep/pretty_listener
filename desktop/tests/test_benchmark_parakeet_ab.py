from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import wave

from pretty_listener.benchmark_context_ab import (
    COMMUNITY_BACKEND,
    DEFAULT_COMMUNITY_REVISION,
    SPEAKER_ASSIGNMENT_POLICY_REVISION,
)
from pretty_listener.benchmark_parakeet_ab import (
    PLAN_FILENAME,
    ParakeetBenchmarkError,
    _selection,
    build_parakeet_summary,
    prepare_parakeet_plan,
    run_parakeet_plan,
)


def _sha256(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _write_wav(path: Path, duration_seconds: float = 30.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    sample_rate = 100
    with wave.open(str(path), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(sample_rate)
        target.writeframes(b"\0\0" * round(duration_seconds * sample_rate))


def _fixture(
    root: Path,
    *,
    duration_seconds: float = 30.0,
) -> tuple[Path, Path, Path, Path, Path]:
    panel_root = root / "panel"
    community_root = root / "community"
    output_root = root / "output"
    wav_path = panel_root / "audio" / "clip.wav"
    words_path = panel_root / "words" / "M.A.words.xml"
    rttm_path = panel_root / "rttm" / "M.rttm"
    _write_wav(wav_path, duration_seconds=duration_seconds)
    words_path.parent.mkdir()
    rttm_path.parent.mkdir()
    words_path.write_text(
        """<words>
        <w starttime="0.1" endtime="0.3">alpha</w>
        <w starttime="29.05" endtime="29.25">beta</w>
        </words>""",
        encoding="utf-8",
    )
    rttm_path.write_text(
        "SPEAKER M 1 0.0 30.0 <NA> <NA> A <NA> <NA>\n",
        encoding="utf-8",
    )
    _write_json(
        panel_root / "MANIFEST.json",
        {
            "dataset": "synthetic-parakeet",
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
    segment = {
        "speaker": "cluster:0",
        "started_at": 0.0,
        "ended_at": duration_seconds,
    }
    _write_json(
        community_root / "results" / "community" / "clip.json",
        {
            "inputs": {"wav_sha256": _sha256(wav_path)},
            "pipeline": {
                "duration_seconds": duration_seconds,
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
                "transcription_turn_count": max(
                    1,
                    math.ceil(duration_seconds / 30.0),
                ),
            },
        },
    )

    binary = root / "fake-nemo-speech"
    binary.write_text(
        """#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys
import wave

args = sys.argv[1:]
input_dir = Path(args[1])
output_dir = Path(args[args.index('--output-dir') + 1])
output_dir.mkdir(parents=True, exist_ok=True)
log_path = Path(os.environ['FAKE_NEMO_LOG'])
with log_path.open('a', encoding='utf-8') as handle:
    handle.write(json.dumps(args) + '\\n')
files = sorted(input_dir.glob('*.wav'))
for source in files:
    with wave.open(str(source), 'rb') as handle:
        source_duration = handle.getnframes() / handle.getframerate()
    if os.environ.get('FAKE_NEMO_BAD_TIMES') == '1':
        words = []
        text = 'voiced but timestamps missing'
    elif '__w0001.wav' in source.name:
        words = [
            {'word': 'beta', 'start': 0.55, 'end': 0.75, 'confidence': 0.9}
        ]
        text = 'beta'
    elif len(files) == 1:
        terminal_end = (
            float(os.environ.get('FAKE_NEMO_TERMINAL_END', '29.25'))
        )
        words = [
            {'word': 'alpha', 'start': 0.1, 'end': 0.3, 'confidence': 0.9},
            {
                'word': 'beta',
                'start': 29.05,
                'end': terminal_end,
                'confidence': 0.9,
            },
        ]
        text = 'alpha beta'
    elif '__w0000.wav' in source.name:
        outside_core_start = source_duration - 0.4
        words = [
            {'word': 'alpha', 'start': 0.1, 'end': 0.3, 'confidence': 0.9},
            {
                'word': 'discard-me',
                'start': outside_core_start,
                'end': outside_core_start + 0.2,
                'confidence': 0.9,
            },
        ]
        text = 'alpha discard-me'
    else:
        words = []
        text = ''
    payload = {
        'file': str(source.resolve()),
        'text': text,
        'confidence': 0.9,
        'duration': 30.0,
        'languages': ['en'],
        'words': words,
    }
    (output_dir / source.with_suffix('.json').name).write_text(
        json.dumps(payload), encoding='utf-8'
    )
""",
        encoding="utf-8",
    )
    binary.chmod(0o755)
    model = root / "parakeet.q8_0.gguf"
    model.write_bytes(b"synthetic-q8-model")
    return panel_root, community_root, output_root, binary, model


def _args(
    panel_root: Path,
    community_root: Path,
    output_root: Path,
    binary: Path,
    model: Path,
    *,
    modes: str = "whole_file,chunks_29_0_5",
) -> argparse.Namespace:
    return argparse.Namespace(
        panel_root=str(panel_root),
        community_results_root=str(community_root),
        output_root=str(output_root),
        nemo_binary=str(binary),
        model_path=str(model),
        model_quantization="q8_0",
        expected_count=1,
        repeats=1,
        modes=modes,
        language="en",
        concurrency=1,
        collar=0.25,
        score_overlap=False,
        community_revision=DEFAULT_COMMUNITY_REVISION,
        timeout_seconds=30.0,
        retry_errors=False,
        max_batches=None,
        prepare_only=False,
    )


class ParakeetCliBenchmarkTest(unittest.TestCase):
    def test_directory_cli_midpoint_ownership_scoring_and_resume(self) -> None:
        with tempfile.TemporaryDirectory() as temp_value:
            root = Path(temp_value)
            panel, community, output, binary, model = _fixture(root)
            call_log = root / "calls.jsonl"
            args = _args(panel, community, output, binary, model)
            with mock.patch.dict(os.environ, {"FAKE_NEMO_LOG": str(call_log)}):
                plan = prepare_parakeet_plan(args)
                receipts = run_parakeet_plan(args, plan)

                self.assertEqual(2, len(receipts))
                self.assertTrue(all(item["status"] == "ok" for item in receipts))
                calls = [json.loads(line) for line in call_log.read_text().splitlines()]
                self.assertEqual(2, len(calls))
                for call in calls:
                    self.assertEqual("transcribe", call[0])
                    self.assertTrue(Path(call[1]).is_absolute())
                    self.assertEqual("inputs", Path(call[1]).name)
                    self.assertIn("--format", call)
                    self.assertEqual("json", call[call.index("--format") + 1])
                    self.assertIn("--word-times", call)
                    self.assertEqual("en", call[call.index("--language") + 1])
                    self.assertEqual("cpu", call[call.index("--device") + 1])
                    self.assertEqual(str(model), call[call.index("--model") + 1])

                chunked = next(
                    item for item in receipts if item["mode_id"] == "chunks_29_0_5"
                )
                self.assertEqual(2, chunked["input_window_count"])
                clip = chunked["clips"][0]
                words = clip["timed_word_transcript"]["words"]
                self.assertEqual(["alpha", "beta"], [word["text"].strip() for word in words])
                self.assertAlmostEqual(29.05, words[1]["started_at"], places=6)
                self.assertEqual(0.0, clip["metrics"]["wer"]["error_rate"])
                self.assertRegex(chunked["input_window_manifest_sha256"], r"^[0-9a-f]{64}$")
                self.assertRegex(
                    chunked["runtime_provenance"]["model"]["sha256"],
                    r"^[0-9a-f]{64}$",
                )
                self.assertIn("peak_process_tree_rss_mb", chunked["timing"])

                summary = build_parakeet_summary(plan, receipts)
                self.assertTrue(summary["complete"])
                self.assertEqual(0.0, summary["aggregate"]["whole_file"]["wer"]["error_rate"])
                self.assertEqual(
                    0.0,
                    summary["aggregate"]["chunks_29_0_5"]["cpwer"]["error_rate"],
                )

                resumed = run_parakeet_plan(args, plan)
                self.assertEqual(receipts, resumed)
                self.assertEqual(2, len(call_log.read_text().splitlines()))

            self.assertTrue((output / PLAN_FILENAME).is_file())
            self.assertTrue((output / "receipts" / "whole_file" / "repeat-1.json").is_file())

    def test_corrupt_word_times_are_atomic_and_retryable(self) -> None:
        with tempfile.TemporaryDirectory() as temp_value:
            root = Path(temp_value)
            panel, community, output, binary, model = _fixture(root)
            call_log = root / "calls.jsonl"
            args = _args(
                panel,
                community,
                output,
                binary,
                model,
                modes="chunks_29_0_5",
            )
            with mock.patch.dict(
                os.environ,
                {
                    "FAKE_NEMO_LOG": str(call_log),
                    "FAKE_NEMO_BAD_TIMES": "1",
                },
            ):
                plan = prepare_parakeet_plan(args)
                failed = run_parakeet_plan(args, plan)
            self.assertEqual("error", failed[0]["status"])
            self.assertTrue(failed[0]["partial_transcript_discarded"])
            self.assertNotIn("clips", failed[0])

            args.retry_errors = True
            with mock.patch.dict(
                os.environ,
                {"FAKE_NEMO_LOG": str(call_log)},
                clear=False,
            ):
                os.environ.pop("FAKE_NEMO_BAD_TIMES", None)
                recovered = run_parakeet_plan(args, plan)
            self.assertEqual("ok", recovered[0]["status"])
            self.assertEqual(2, len(call_log.read_text().splitlines()))

    def test_long_chunk_modes_use_exact_windows_and_midpoint_ownership(self) -> None:
        with tempfile.TemporaryDirectory() as temp_value:
            root = Path(temp_value)
            panel, community, output, binary, model = _fixture(
                root,
                duration_seconds=240.0,
            )
            call_log = root / "calls.jsonl"
            args = _args(
                panel,
                community,
                output,
                binary,
                model,
                modes="chunks_59_0_5,chunks_119_0_5",
            )
            with mock.patch.dict(os.environ, {"FAKE_NEMO_LOG": str(call_log)}):
                plan = prepare_parakeet_plan(args)
                receipts = run_parakeet_plan(args, plan)

            self.assertEqual(2, len(receipts))
            self.assertTrue(all(item["status"] == "ok" for item in receipts))
            calls = [json.loads(line) for line in call_log.read_text().splitlines()]
            self.assertEqual(2, len(calls))
            self.assertTrue(all(call[0] == "transcribe" for call in calls))

            by_mode = {str(item["mode_id"]): item for item in receipts}
            expected = {
                "chunks_59_0_5": (5, 59.0, 59.5, 59.05),
                "chunks_119_0_5": (3, 119.0, 119.5, 119.05),
            }
            for mode_id, (count, core_end, decode_end, second_word_start) in expected.items():
                receipt = by_mode[mode_id]
                self.assertEqual(count, receipt["input_window_count"])
                first_window = receipt["input_windows"][0]
                self.assertEqual(core_end, first_window["core_end"])
                self.assertEqual(decode_end, first_window["decode_end"])
                words = receipt["clips"][0]["timed_word_transcript"]["words"]
                self.assertEqual(
                    ["alpha", "beta"],
                    [word["text"].strip() for word in words],
                )
                self.assertAlmostEqual(
                    second_word_start,
                    words[1]["started_at"],
                    places=6,
                )

            summary = build_parakeet_summary(plan, receipts)
            self.assertTrue(summary["complete"])
            self.assertEqual(
                {"chunks_59_0_5", "chunks_119_0_5"},
                set(summary["aggregate"]),
            )
            self.assertIn(
                summary["selection"]["selected_mode"],
                {"chunks_59_0_5", "chunks_119_0_5"},
            )

    def test_selection_uses_speed_only_inside_quarter_point_wer_tie(self) -> None:
        def aggregate_entry(wer: float, rtf: float) -> dict[str, object]:
            return {
                "wer": {"error_rate": wer},
                "timing": {"rtf": rtf},
            }

        near_tie = _selection(
            {
                "chunks_59_0_5": aggregate_entry(0.200, 0.50),
                "chunks_119_0_5": aggregate_entry(0.202, 0.40),
            }
        )
        self.assertEqual("chunks_119_0_5", near_tie["selected_mode"])
        self.assertEqual(
            ["chunks_59_0_5", "chunks_119_0_5"],
            near_tie["ranked_modes"],
        )

        outside_tie = _selection(
            {
                "chunks_59_0_5": aggregate_entry(0.200, 0.50),
                "chunks_119_0_5": aggregate_entry(0.203, 0.40),
            }
        )
        self.assertEqual("chunks_59_0_5", outside_tie["selected_mode"])

    def test_tdt_terminal_duration_overrun_is_bounded_and_clamped(self) -> None:
        with tempfile.TemporaryDirectory() as temp_value:
            root = Path(temp_value)
            panel, community, output, binary, model = _fixture(root)
            call_log = root / "calls.jsonl"
            args = _args(
                panel,
                community,
                output,
                binary,
                model,
                modes="whole_file",
            )
            with mock.patch.dict(
                os.environ,
                {
                    "FAKE_NEMO_LOG": str(call_log),
                    "FAKE_NEMO_TERMINAL_END": "30.24",
                },
            ):
                plan = prepare_parakeet_plan(args)
                receipts = run_parakeet_plan(args, plan)
            self.assertEqual("ok", receipts[0]["status"])
            words = receipts[0]["clips"][0]["timed_word_transcript"]["words"]
            self.assertAlmostEqual(30.0, words[-1]["ended_at"], places=6)

        with tempfile.TemporaryDirectory() as temp_value:
            root = Path(temp_value)
            panel, community, output, binary, model = _fixture(root)
            call_log = root / "calls.jsonl"
            args = _args(
                panel,
                community,
                output,
                binary,
                model,
                modes="whole_file",
            )
            with mock.patch.dict(
                os.environ,
                {
                    "FAKE_NEMO_LOG": str(call_log),
                    "FAKE_NEMO_TERMINAL_END": "30.75",
                },
            ):
                plan = prepare_parakeet_plan(args)
                receipts = run_parakeet_plan(args, plan)
            self.assertEqual("error", receipts[0]["status"])
            self.assertTrue(receipts[0]["partial_transcript_discarded"])
            self.assertRegex(
                receipts[0]["error"]["message"],
                "out-of-window timestamp",
            )

    def test_model_checksum_is_revalidated_before_cli(self) -> None:
        with tempfile.TemporaryDirectory() as temp_value:
            root = Path(temp_value)
            panel, community, output, binary, model = _fixture(root)
            call_log = root / "calls.jsonl"
            args = _args(panel, community, output, binary, model)
            plan = prepare_parakeet_plan(args)
            model.write_bytes(b"changed")

            with mock.patch.dict(os.environ, {"FAKE_NEMO_LOG": str(call_log)}):
                with self.assertRaisesRegex(
                    ParakeetBenchmarkError,
                    "model or nemo-speech binary changed",
                ):
                    run_parakeet_plan(args, plan)
            self.assertFalse(call_log.exists())


if __name__ == "__main__":
    unittest.main()
