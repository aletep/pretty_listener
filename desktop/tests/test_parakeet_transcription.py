from __future__ import annotations

import concurrent.futures
import json
import os
from pathlib import Path
import queue
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import wave

from pretty_listener.parakeet_install import ParakeetRuntime
from pretty_listener.models import (
    SpeakerTurn,
    TranscribedTurnResult,
    TranscriptionResult,
)
from pretty_listener.parakeet_transcription import (
    PARAKEET_BACKEND_ID,
    ParakeetBatchInput,
    ParakeetCancelledError,
    ParakeetOutputError,
    ParakeetProcessError,
    _run_process_atomic,
    _runtime_environment,
    _set_linux_parent_death_signal,
    decode_parakeet_timed_media_batch,
    decode_parakeet_timed_media_with_details,
)
from pretty_listener.transcription import (
    _transcribe_turns,
    resolve_whisper_runtime,
    transcribe_attributed_media_job,
)


def _write_wav(path: Path, duration: float) -> None:
    sample_rate = 16_000
    with wave.open(str(path), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(sample_rate)
        target.writeframes(b"\0\0" * round(duration * sample_rate))


def _fake_runtime(root: Path) -> tuple[ParakeetRuntime, Path]:
    call_log = root / "calls.jsonl"
    binary = root / "nemo-speech"
    binary.write_text(
        """#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys
import time
import wave

args = sys.argv[1:]
input_dir = Path(args[1])
output_dir = Path(args[args.index('--output-dir') + 1])
output_dir.mkdir(parents=True, exist_ok=True)
if os.environ.get('FAKE_NEMO_CALL_LOG'):
    with Path(os.environ['FAKE_NEMO_CALL_LOG']).open('a', encoding='utf-8') as out:
        out.write(json.dumps(args) + '\\n')
if os.environ.get('FAKE_NEMO_PID'):
    Path(os.environ['FAKE_NEMO_PID']).write_text(str(os.getpid()))
if os.environ.get('FAKE_NEMO_SLEEP'):
    time.sleep(float(os.environ['FAKE_NEMO_SLEEP']))
if os.environ.get('FAKE_NEMO_EXIT'):
    print('synthetic failure', file=sys.stderr)
    raise SystemExit(int(os.environ['FAKE_NEMO_EXIT']))

for source in sorted(input_dir.glob('*.wav')):
    with wave.open(str(source), 'rb') as wav:
        duration = wav.getnframes() / wav.getframerate()
    if os.environ.get('FAKE_NEMO_PARTIAL'):
        words = [{'word': 'alpha', 'start': 0.1, 'end': 0.3}]
        text = 'alpha beta'
    elif os.environ.get('FAKE_NEMO_CORRUPT'):
        words = []
        text = 'voiced without timestamps'
    elif 'chunks_29_0_5__w0001' in source.name:
        words = [{'word': 'gamma', 'start': 0.55, 'end': 0.75}]
        text = 'gamma'
    elif 'chunks_59_0_5__w0001' in source.name:
        words = [{'word': 'omega', 'start': 0.55, 'end': 0.75}]
        text = 'omega'
    elif 'whole_file' in source.name:
        words = [
            {'word': 'alpha', 'start': 0.1, 'end': 0.3},
            {'word': 'beta', 'start': min(0.5, duration), 'end': min(0.7, duration)},
        ]
        text = 'alpha beta'
    elif 'chunks_' in source.name:
        words = [
            {'word': 'alpha', 'start': 0.1, 'end': 0.3},
            {'word': 'beta', 'start': 0.5, 'end': 0.7},
        ]
        text = 'alpha beta'
    else:
        words = [{'word': source.stem, 'start': 0.1, 'end': min(0.4, duration)}]
        text = source.stem
    payload = {
        'file': str(source.resolve()),
        'text': text,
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
    model.write_bytes(b"fake model")
    return (
        ParakeetRuntime(
            executable=binary,
            model_path=model,
            model_revision="test-revision",
            model_sha256="test-sha",
            runtime_version="1.0.0",
            runtime_source_revision="test-runtime",
            runtime_backend=PARAKEET_BACKEND_ID,
            runtime_device="cpu",
        ),
        call_log,
    )


class ParakeetTranscriptionTest(unittest.TestCase):
    def test_native_runtime_environment_rejects_loader_injection(self) -> None:
        with tempfile.TemporaryDirectory() as value:
            root = Path(value) / "runtime"
            (root / "bin").mkdir(parents=True)
            (root / "lib").mkdir()
            model = root.parent / "model.gguf"
            model.write_bytes(b"model")
            runtime = ParakeetRuntime(
                executable=root / "bin" / "nemo-speech",
                model_path=model,
            )
            with mock.patch.dict(
                os.environ,
                {
                    "LD_PRELOAD": "/untrusted/preload.so",
                    "LD_AUDIT": "/untrusted/audit.so",
                    "LD_LIBRARY_PATH": "/untrusted/lib",
                    "DYLD_INSERT_LIBRARIES": "/untrusted/insert.dylib",
                },
            ):
                environment = _runtime_environment(runtime)

        self.assertNotIn("LD_PRELOAD", environment)
        self.assertNotIn("LD_AUDIT", environment)
        self.assertNotIn("DYLD_INSERT_LIBRARIES", environment)
        if sys.platform.startswith("linux"):
            self.assertEqual(str(root / "lib"), environment["LD_LIBRARY_PATH"])
            self.assertNotIn("/untrusted/lib", environment["LD_LIBRARY_PATH"])

    def test_runtime_descriptor_never_enters_whisper_cuda_resolution(self) -> None:
        with mock.patch(
            "pretty_listener.transcription._resolve_cuda_runtime",
            side_effect=AssertionError("Whisper CUDA resolver must not run"),
        ):
            runtime = resolve_whisper_runtime(
                "parakeet",
                device_preference="cuda",
                device_index=3,
            )

        self.assertEqual("cpu", runtime.device)
        self.assertEqual("q8_0", runtime.compute_type)

    def test_short_auto_is_one_process_dual_pass_and_selects_more_words(self) -> None:
        with tempfile.TemporaryDirectory() as value:
            root = Path(value)
            wav_path = root / "source.wav"
            _write_wav(wav_path, 30.0)
            runtime, call_log = _fake_runtime(root)
            progress: list[tuple[int, int]] = []
            with mock.patch.dict(
                os.environ,
                {"FAKE_NEMO_CALL_LOG": str(call_log)},
            ):
                outcome = decode_parakeet_timed_media_with_details(
                    wav_path,
                    runtime=runtime,
                    profile="auto",
                    language="en",
                    progress_callback=lambda done, total: progress.append(
                        (done, total)
                    ),
                )

            self.assertEqual("short_dual", outcome.profile)
            self.assertEqual("chunks_29_0_5", outcome.selected_candidate)
            self.assertEqual(
                {"whole_file": 2, "chunks_29_0_5": 3},
                outcome.candidate_word_counts,
            )
            self.assertEqual(
                ["alpha", "beta", "gamma"],
                [word.text.strip() for word in outcome.transcript.words],
            )
            self.assertAlmostEqual(29.05, outcome.transcript.words[-1].started_at)
            calls = [json.loads(line) for line in call_log.read_text().splitlines()]
            self.assertEqual(1, len(calls))
            self.assertIn("--word-times", calls[0])
            self.assertEqual("cpu", calls[0][calls[0].index("--device") + 1])
            self.assertEqual([(0, 3), (3, 3)], progress)
            # Temporary input/output directories are gone after the atomic return.
            self.assertFalse(Path(calls[0][1]).exists())

    def test_under_29_seconds_collapses_identical_dual_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as value:
            root = Path(value)
            wav_path = root / "source.wav"
            _write_wav(wav_path, 3.0)
            runtime, call_log = _fake_runtime(root)
            previous_directory = Path.cwd()
            try:
                os.chdir(root)
                with mock.patch.dict(
                    os.environ,
                    {"FAKE_NEMO_CALL_LOG": str(call_log)},
                ):
                    outcome = decode_parakeet_timed_media_with_details(
                        "source.wav",
                        runtime=runtime,
                        profile="auto",
                    )
            finally:
                os.chdir(previous_directory)

            self.assertEqual("short_single", outcome.profile)
            self.assertEqual("whole_file", outcome.selected_candidate)
            self.assertEqual({"whole_file": 2}, outcome.candidate_word_counts)
            self.assertEqual(str(wav_path.resolve()), outcome.transcript.audio_path)
            self.assertEqual(1, len(call_log.read_text().splitlines()))

    def test_long_profile_uses_59_second_cores_and_midpoint_ownership(self) -> None:
        with tempfile.TemporaryDirectory() as value:
            root = Path(value)
            wav_path = root / "source.wav"
            _write_wav(wav_path, 61.0)
            runtime, call_log = _fake_runtime(root)
            with mock.patch.dict(
                os.environ,
                {"FAKE_NEMO_CALL_LOG": str(call_log)},
            ):
                outcome = decode_parakeet_timed_media_with_details(
                    wav_path,
                    runtime=runtime,
                    profile="chunks_59_0_5",
                )

            self.assertEqual("chunks_59_0_5", outcome.selected_candidate)
            self.assertEqual(3, len(outcome.transcript.words))
            self.assertAlmostEqual(59.05, outcome.transcript.words[-1].started_at)
            call = json.loads(call_log.read_text().splitlines()[0])
            input_names = sorted(path.name for path in Path(call[1]).glob("*.wav"))
            # Inputs are intentionally gone; the progress/count proves two windows.
            self.assertEqual({"chunks_59_0_5": 3}, outcome.candidate_word_counts)
            self.assertEqual([], input_names)

    def test_batch_decodes_multiple_turns_with_one_model_load(self) -> None:
        with tempfile.TemporaryDirectory() as value:
            root = Path(value)
            first = root / "first.wav"
            second = root / "second.wav"
            _write_wav(first, 1.0)
            _write_wav(second, 1.0)
            runtime, call_log = _fake_runtime(root)
            with mock.patch.dict(
                os.environ,
                {"FAKE_NEMO_CALL_LOG": str(call_log)},
            ):
                results = decode_parakeet_timed_media_batch(
                    (
                        ParakeetBatchInput("a", str(first)),
                        ParakeetBatchInput("b", str(second)),
                    ),
                    runtime=runtime,
                )

            self.assertEqual(["a", "b"], list(results))
            self.assertEqual(1, len(call_log.read_text().splitlines()))
            self.assertEqual("item_0000__w0000", results["a"].words[0].text.strip())
            self.assertEqual("item_0001__w0000", results["b"].words[0].text.strip())

    def test_production_turn_path_never_loads_whisper_and_streams_in_order(self) -> None:
        with tempfile.TemporaryDirectory() as value:
            root = Path(value)
            runtime, call_log = _fake_runtime(root)
            turns = [
                SpeakerTurn(
                    source="remote",
                    started_at=float(index),
                    ended_at=float(index + 1),
                    sample_rate=16_000,
                    pcm_bytes=b"\0\0" * 16_000,
                    local_cluster_id=index,
                )
                for index in range(2)
            ]
            events: queue.Queue[object] = queue.Queue()
            with (
                mock.patch.dict(
                    os.environ,
                    {"FAKE_NEMO_CALL_LOG": str(call_log)},
                ),
                mock.patch(
                    "pretty_listener.transcription._resolve_parakeet_job_runtime",
                    return_value=runtime,
                ),
                mock.patch(
                    "pretty_listener.transcription._load_model",
                    side_effect=AssertionError("Whisper must not load"),
                ),
            ):
                results = _transcribe_turns(
                    turns,
                    model_size="parakeet",
                    event_queue=events,
                    job_id="job",
                    dialog_id=7,
                )

            self.assertEqual(2, len(results))
            self.assertEqual([0, 1], [result.local_cluster_id for result in results])
            self.assertEqual(1, len(call_log.read_text().splitlines()))
            streamed = []
            while not events.empty():
                event = events.get_nowait()
                if isinstance(event, TranscribedTurnResult):
                    streamed.append(event)
            self.assertEqual([1, 2], [event.turn_index for event in streamed])
            self.assertEqual(results, [event.result for event in streamed])

    def test_corrupt_one_output_discards_the_complete_dual_result(self) -> None:
        with tempfile.TemporaryDirectory() as value:
            root = Path(value)
            wav_path = root / "source.wav"
            _write_wav(wav_path, 30.0)
            runtime, _call_log = _fake_runtime(root)
            with mock.patch.dict(os.environ, {"FAKE_NEMO_CORRUPT": "1"}):
                with self.assertRaises(ParakeetOutputError) as raised:
                    decode_parakeet_timed_media_with_details(
                        wav_path,
                        runtime=runtime,
                    )

            self.assertTrue(raised.exception.partial_transcript_discarded)

    def test_text_and_word_array_must_describe_the_same_hypothesis(self) -> None:
        with tempfile.TemporaryDirectory() as value:
            root = Path(value)
            wav_path = root / "source.wav"
            _write_wav(wav_path, 1.0)
            runtime, _call_log = _fake_runtime(root)
            with mock.patch.dict(os.environ, {"FAKE_NEMO_PARTIAL": "1"}):
                with self.assertRaisesRegex(
                    ParakeetOutputError,
                    "text and timed words disagree",
                ):
                    decode_parakeet_timed_media_with_details(
                        wav_path,
                        runtime=runtime,
                        profile="whole_file",
                    )

    def test_attributed_output_failure_retries_parakeet_turn_batch_not_whisper(
        self,
    ) -> None:
        turn = SpeakerTurn(
            source="remote",
            started_at=10.0,
            ended_at=11.0,
            sample_rate=16_000,
            pcm_bytes=b"",
            audio_path="/tmp/media.wav",
            audio_start_seconds=0.0,
            audio_end_seconds=1.0,
        )
        expected = TranscriptionResult(
            source="remote",
            started_at=10.0,
            ended_at=11.0,
            recognized_at=12.0,
            language="en",
            language_probability=None,
            text="fallback",
        )
        runtime = mock.Mock()
        with (
            mock.patch(
                "pretty_listener.transcription._resolve_parakeet_job_runtime",
                return_value=runtime,
            ),
            mock.patch(
                "pretty_listener.parakeet_transcription.decode_parakeet_timed_media",
                side_effect=ParakeetOutputError("bad dual output"),
            ),
            mock.patch(
                "pretty_listener.transcription._transcribe_parakeet_turns",
                return_value=[expected],
            ) as fallback,
            mock.patch(
                "pretty_listener.transcription._load_model",
                side_effect=AssertionError("Whisper must not load"),
            ),
        ):
            results = transcribe_attributed_media_job(
                [turn],
                "parakeet",
                "cpu",
                "q8_0",
                0,
                "job",
                7,
                "media.wav",
                duration_seconds=1.0,
            )

        self.assertEqual([expected], results)
        fallback.assert_called_once()
        self.assertIs(runtime, fallback.call_args.kwargs["runtime"])

    def test_nonzero_exit_is_typed_and_atomic(self) -> None:
        with tempfile.TemporaryDirectory() as value:
            root = Path(value)
            wav_path = root / "source.wav"
            _write_wav(wav_path, 1.0)
            runtime, _call_log = _fake_runtime(root)
            with mock.patch.dict(os.environ, {"FAKE_NEMO_EXIT": "7"}):
                with self.assertRaises(ParakeetProcessError) as raised:
                    decode_parakeet_timed_media_with_details(
                        wav_path,
                        runtime=runtime,
                        profile="whole_file",
                    )

            self.assertEqual(7, raised.exception.return_code)
            self.assertIn("synthetic failure", raised.exception.stderr)

    def test_cancellation_terminates_and_reaps_cli(self) -> None:
        with tempfile.TemporaryDirectory() as value:
            root = Path(value)
            wav_path = root / "source.wav"
            pid_path = root / "pid"
            _write_wav(wav_path, 1.0)
            runtime, _call_log = _fake_runtime(root)
            cancellation = threading.Event()
            timer = threading.Timer(0.15, cancellation.set)
            timer.start()
            started = time.monotonic()
            try:
                with mock.patch.dict(
                    os.environ,
                    {
                        "FAKE_NEMO_SLEEP": "10",
                        "FAKE_NEMO_PID": str(pid_path),
                    },
                ):
                    with self.assertRaises(ParakeetCancelledError):
                        decode_parakeet_timed_media_with_details(
                            wav_path,
                            runtime=runtime,
                            profile="whole_file",
                            cancellation_check=cancellation.is_set,
                        )
            finally:
                timer.cancel()

            self.assertLess(time.monotonic() - started, 2.0)
            pid = int(pid_path.read_text())
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux PDEATHSIG")
    def test_linux_cli_is_started_with_parent_death_guard(self) -> None:
        process = mock.Mock()
        process.poll.return_value = 0
        process.wait.return_value = 0
        with tempfile.TemporaryDirectory() as value:
            root = Path(value)
            with mock.patch(
                "pretty_listener.parakeet_transcription.subprocess.Popen",
                return_value=process,
            ) as popen:
                _run_process_atomic(
                    ("fake",),
                    work_dir=root,
                    timeout_seconds=1.0,
                    cancellation_check=None,
                )

        self.assertIs(_set_linux_parent_death_signal, popen.call_args.kwargs["preexec_fn"])


if __name__ == "__main__":
    unittest.main()
