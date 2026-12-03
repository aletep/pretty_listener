from __future__ import annotations

import concurrent.futures
import hashlib
import os
import pickle
import queue
import subprocess
import sys
import tempfile
import threading
import types
import unittest
import wave
from dataclasses import replace
from pathlib import Path
from unittest import mock

from pretty_listener.config import (
    MODEL_CHOICES,
    memory_safe_worker_count,
    transcription_worker_count,
)
from pretty_listener.models import (
    AudioBatch,
    ProcessingProgress,
    SpeakerAssignmentPlan,
    SpeakerTurn,
    TranscribedTurnResult,
    TranscriptionResult,
)
from pretty_listener.transcription import (
    ChunkedTimedMediaDecodeError,
    CudaDeviceInfo,
    CudaRuntimeProbe,
    TimedMediaDecodeWindow,
    TimedWordToken,
    TimedWordTranscript,
    WhisperRuntime,
    TranscriptionService,
    _load_model,
    _probe_cuda_runtime,
    _WordTimestampsUnavailable,
    _huggingface_resolve_url,
    _transcribe_attributed_media,
    _transcribe_turns,
    _transcribe_turn,
    _whisper_model_path_has_required_files,
    _write_temp_wav,
    attribute_timed_media,
    build_chunked_timed_media_windows,
    decode_chunked_timed_media,
    decode_timed_media,
    decode_timed_windows,
    huggingface_download_mode,
    huggingface_endpoint,
    huggingface_token,
    normalize_proxy_environment,
    list_whisper_devices,
    list_nvidia_devices,
    preload_model_job,
    resolve_whisper_runtime,
    should_use_attributed_media,
    should_use_attributed_chunks,
    transcribe_attributed_chunks_job,
    transcribe_attributed_media_job,
    transcribe_batch,
    transcribe_live_attributed_job,
    whisper_model_download_request,
)


def fake_transcribe(
    batch: AudioBatch, model_size: str, device: str, compute_type: str
) -> TranscriptionResult:
    return TranscriptionResult(
        source=batch.source,
        started_at=batch.started_at,
        ended_at=batch.ended_at,
        recognized_at=3.0,
        language="en",
        language_probability=1.0,
        text=f"{model_size}/{device}/{compute_type}",
        device_name=batch.device_name,
    )


def write_silent_wav(
    path: Path,
    duration_seconds: float,
    *,
    sample_rate: int = 100,
) -> None:
    with wave.open(str(path), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(sample_rate)
        target.writeframes(b"\0\0" * round(duration_seconds * sample_rate))


class TranscriptionTest(unittest.TestCase):
    def test_whole_media_mode_requires_bounded_referenced_audio(self) -> None:
        referenced = SpeakerTurn(
            source="remote",
            started_at=0.0,
            ended_at=2.0,
            sample_rate=16_000,
            pcm_bytes=b"",
            audio_path="/tmp/media.wav",
            audio_start_seconds=0.0,
            audio_end_seconds=2.0,
        )
        missing_reference = SpeakerTurn(
            source="remote",
            started_at=0.0,
            ended_at=2.0,
            sample_rate=16_000,
            pcm_bytes=b"",
        )

        self.assertTrue(should_use_attributed_media([referenced], 300.0))
        self.assertFalse(should_use_attributed_media([referenced], 300.01))
        self.assertFalse(should_use_attributed_media([missing_reference], 2.0))
        self.assertFalse(should_use_attributed_media([], 2.0))

    def test_chunked_media_mode_only_accepts_long_referenced_audio(self) -> None:
        referenced = SpeakerTurn(
            source="remote",
            started_at=0.0,
            ended_at=301.0,
            sample_rate=16_000,
            pcm_bytes=b"",
            audio_path="/tmp/media.wav",
            audio_start_seconds=0.0,
            audio_end_seconds=301.0,
        )

        self.assertTrue(should_use_attributed_chunks([referenced], 301.0))
        self.assertFalse(should_use_attributed_chunks([referenced], 300.0))
        self.assertFalse(
            should_use_attributed_chunks(
                [replace(referenced, audio_path=None)],
                301.0,
            )
        )

    def test_chunked_window_builder_supports_all_thirty_second_variants(self) -> None:
        for core_seconds, context_seconds in (
            (29.0, 0.5),
            (28.0, 1.0),
            (27.5, 1.25),
        ):
            windows = build_chunked_timed_media_windows(
                80.0,
                core_seconds=core_seconds,
                context_seconds=context_seconds,
            )

            self.assertEqual(0.0, windows[0].core_start)
            self.assertEqual(80.0, windows[-1].core_end)
            self.assertTrue(
                all(
                    left.core_end == right.core_start
                    for left, right in zip(windows, windows[1:])
                )
            )
            self.assertTrue(
                all(
                    window.decode_end - window.decode_start <= 30.0
                    for window in windows
                )
            )

        self.assertEqual(
            (
                TimedMediaDecodeWindow(0.0, 29.0, 0.0, 29.5),
                TimedMediaDecodeWindow(29.0, 58.0, 28.5, 58.5),
                TimedMediaDecodeWindow(58.0, 61.0, 57.5, 61.0),
            ),
            build_chunked_timed_media_windows(
                61.0,
                core_seconds=29.0,
                context_seconds=0.5,
            ),
        )

    def test_chunked_decode_shifts_words_owns_midpoints_and_deduplicates_seams(
        self,
    ) -> None:
        class Word:
            def __init__(self, start: float, end: float, text: str) -> None:
                self.start = start
                self.end = end
                self.word = text

        class Info:
            def __init__(self, language: str, probability: float) -> None:
                self.language = language
                self.language_probability = probability

        calls: list[tuple[str, float]] = []
        temporary_paths: list[Path] = []
        words_by_window = [
            [
                Word(4.0, 4.4, " first"),
                Word(27.5, 27.9, " no"),
                Word(27.79, 28.19, " Seam,"),
            ],
            [
                Word(0.82, 1.22, " seam"),
                Word(1.1, 1.4, " no"),
                Word(10.0, 10.4, " middle"),
                Word(28.8, 29.2, " boundary"),
            ],
            [Word(0.8, 1.2, " boundary"), Word(6.0, 6.0, " last")],
        ]
        languages = [("en", 0.8), ("en", 0.6), ("ru", 0.9)]

        class WindowModel:
            def transcribe(self, path: str, **kwargs):  # type: ignore[no-untyped-def]
                index = len(calls)
                temporary_paths.append(Path(path))
                with wave.open(path, "rb") as source:
                    duration = source.getnframes() / source.getframerate()
                calls.append((path, duration))
                words = words_by_window[index]
                segment = types.SimpleNamespace(
                    text="".join(word.word for word in words),
                    words=words,
                )
                language, probability = languages[index]
                return [segment], Info(language, probability)

        with tempfile.TemporaryDirectory() as temp_dir:
            audio_path = Path(temp_dir) / "source.wav"
            write_silent_wav(audio_path, 61.0)

            transcript = decode_chunked_timed_media(
                str(audio_path),
                WindowModel(),
                duration_seconds=61.0,
                core_seconds=28.0,
                context_seconds=1.0,
            )

        self.assertEqual([29.0, 30.0, 6.0], [call[1] for call in calls])
        self.assertEqual(
            [" first", " no", " Seam,", " no", " middle", " boundary", " last"],
            [word.text for word in transcript.words],
        )
        self.assertEqual(
            1,
            sum("seam" in word.text.casefold() for word in transcript.words),
        )
        self.assertEqual(1, sum("boundary" in word.text for word in transcript.words))
        self.assertEqual(2, sum(word.text.strip() == "no" for word in transcript.words))
        self.assertEqual(61.0, transcript.words[-1].started_at)
        self.assertEqual(61.0, transcript.words[-1].ended_at)
        self.assertEqual(
            sorted(word.started_at for word in transcript.words),
            [word.started_at for word in transcript.words],
        )
        self.assertEqual("en", transcript.language)
        self.assertAlmostEqual(
            (0.8 * 3 + 0.6 * 2) / 5,
            transcript.language_probability or 0.0,
        )
        self.assertTrue(all(not path.exists() for path in temporary_paths))

    def test_chunked_decode_preserves_touching_repeated_words_at_a_seam(self) -> None:
        class Word:
            def __init__(self, start: float, end: float, text: str) -> None:
                self.start = start
                self.end = end
                self.word = text

        words_by_window = (
            (Word(27.85, 28.0, " no"),),
            (Word(1.0, 1.15, " no"),),
        )

        class RepetitionModel:
            calls = 0

            def transcribe(self, path: str, **kwargs):  # type: ignore[no-untyped-def]
                index = self.calls
                self.calls += 1
                words = words_by_window[index]
                return (
                    [types.SimpleNamespace(text=" no", words=words)],
                    FakeInfo(),
                )

        with tempfile.TemporaryDirectory() as temp_dir:
            audio_path = Path(temp_dir) / "source.wav"
            write_silent_wav(audio_path, 29.0)
            transcript = decode_chunked_timed_media(
                str(audio_path),
                RepetitionModel(),
                duration_seconds=29.0,
                core_seconds=28.0,
                context_seconds=1.0,
            )

        self.assertEqual(["no", "no"], [word.text.strip() for word in transcript.words])
        self.assertEqual(
            [(27.85, 28.0), (28.0, 28.15)],
            [(word.started_at, word.ended_at) for word in transcript.words],
        )

    def test_timed_windows_allow_core_gaps_but_reject_core_overlap(self) -> None:
        valid = (
            TimedMediaDecodeWindow(0.0, 1.0, 0.0, 1.5),
            TimedMediaDecodeWindow(3.0, 4.0, 2.5, 4.5),
        )
        overlapping = (
            valid[0],
            TimedMediaDecodeWindow(0.9, 2.0, 0.5, 2.5),
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            audio_path = Path(temp_dir) / "source.wav"
            write_silent_wav(audio_path, 5.0)

            empty_model = mock.Mock()
            empty_model.transcribe.return_value = ([], FakeInfo())
            transcript = decode_timed_windows(
                str(audio_path),
                empty_model,
                duration_seconds=5.0,
                windows=valid,
            )
            with self.assertRaisesRegex(ValueError, "non-overlapping"):
                decode_timed_windows(
                    str(audio_path),
                    empty_model,
                    duration_seconds=5.0,
                    windows=overlapping,
                )
            with self.assertRaisesRegex(ValueError, "at least one window"):
                decode_timed_windows(
                    str(audio_path),
                    empty_model,
                    duration_seconds=5.0,
                    windows=(),
                )

        self.assertEqual(2, empty_model.transcribe.call_count)
        self.assertEqual((), transcript.words)

    def test_chunked_decode_wraps_missing_word_timestamps_without_partial_output(
        self,
    ) -> None:
        temporary_paths: list[Path] = []

        class Segment:
            text = "voiced text"
            words = None

        class NoWordModel:
            def transcribe(self, path: str, **kwargs):  # type: ignore[no-untyped-def]
                temporary_paths.append(Path(path))
                return [Segment()], FakeInfo()

        with tempfile.TemporaryDirectory() as temp_dir:
            audio_path = Path(temp_dir) / "source.wav"
            write_silent_wav(audio_path, 35.0)

            with self.assertRaises(ChunkedTimedMediaDecodeError) as raised:
                decode_chunked_timed_media(
                    str(audio_path),
                    NoWordModel(),
                    duration_seconds=35.0,
                )

        self.assertEqual(1, raised.exception.window_index)
        self.assertEqual(2, raised.exception.total_windows)
        self.assertIn("word timestamps", str(raised.exception))
        self.assertIn("fall back for the whole file", str(raised.exception))
        self.assertTrue(all(not path.exists() for path in temporary_paths))
        restored = pickle.loads(pickle.dumps(raised.exception))
        self.assertEqual(1, restored.window_index)
        self.assertEqual(raised.exception.window, restored.window)

    def test_chunked_decode_wraps_invalid_timestamps_and_out_of_memory(self) -> None:
        invalid_word = types.SimpleNamespace(start=float("nan"), end=0.5, word=" bad")
        invalid_segment = types.SimpleNamespace(text=" bad", words=[invalid_word])
        invalid_model = mock.Mock()
        invalid_model.transcribe.return_value = ([invalid_segment], FakeInfo())
        oom_model = mock.Mock()
        oom_model.transcribe.side_effect = MemoryError("out of memory")

        with tempfile.TemporaryDirectory() as temp_dir:
            audio_path = Path(temp_dir) / "source.wav"
            write_silent_wav(audio_path, 35.0)

            with self.assertRaises(ChunkedTimedMediaDecodeError) as invalid:
                decode_chunked_timed_media(
                    str(audio_path),
                    invalid_model,
                    duration_seconds=35.0,
                )
            with self.assertRaises(ChunkedTimedMediaDecodeError) as oom:
                decode_chunked_timed_media(
                    str(audio_path),
                    oom_model,
                    duration_seconds=35.0,
                )

        self.assertIn("invalid word timestamp", str(invalid.exception))
        self.assertIn("ASR ran out of memory", str(oom.exception))

    def test_timed_decode_clamps_only_small_finite_timestamp_drift(self) -> None:
        tiny_drift_segment = types.SimpleNamespace(
            text=" first last",
            words=[
                types.SimpleNamespace(start=-0.04, end=0.2, word=" first"),
                types.SimpleNamespace(start=0.8, end=1.04, word=" last"),
            ],
        )
        tiny_drift_model = mock.Mock()
        tiny_drift_model.transcribe.return_value = (
            [tiny_drift_segment],
            FakeInfo(),
        )
        gross_drift_segment = types.SimpleNamespace(
            text=" corrupt",
            words=[
                types.SimpleNamespace(start=0.8, end=1.2, word=" corrupt")
            ],
        )
        gross_drift_model = mock.Mock()
        gross_drift_model.transcribe.return_value = (
            [gross_drift_segment],
            FakeInfo(),
        )

        transcript = decode_timed_media(
            "/tmp/media.wav",
            tiny_drift_model,
            duration_seconds=1.0,
        )
        with self.assertRaisesRegex(
            RuntimeError,
            "outside the decoded audio window",
        ):
            decode_timed_media(
                "/tmp/media.wav",
                gross_drift_model,
                duration_seconds=1.0,
            )

        self.assertEqual(
            [(0.0, 0.2), (0.8, 1.0)],
            [(word.started_at, word.ended_at) for word in transcript.words],
        )

    def test_chunked_decode_atomically_rejects_gross_finite_timestamp(self) -> None:
        calls = 0

        class GrossTimestampModel:
            def transcribe(self, path: str, **kwargs):  # type: ignore[no-untyped-def]
                nonlocal calls
                calls += 1
                if calls == 1:
                    word = types.SimpleNamespace(
                        start=0.1,
                        end=0.5,
                        word=" valid",
                    )
                else:
                    word = types.SimpleNamespace(
                        start=0.1,
                        end=100.0,
                        word=" corrupt",
                    )
                return [types.SimpleNamespace(text=word.word, words=[word])], FakeInfo()

        with tempfile.TemporaryDirectory() as temp_dir:
            audio_path = Path(temp_dir) / "source.wav"
            write_silent_wav(audio_path, 35.0)

            with self.assertRaises(ChunkedTimedMediaDecodeError) as raised:
                decode_chunked_timed_media(
                    str(audio_path),
                    GrossTimestampModel(),
                    duration_seconds=35.0,
                )

        self.assertEqual(2, calls)
        self.assertEqual(2, raised.exception.window_index)
        self.assertIn("outside the decoded audio window", str(raised.exception))
        self.assertIn("Discard the partial", str(raised.exception))

    def test_chunked_decode_can_cancel_between_windows(self) -> None:
        cancelled = False
        calls = 0

        class EmptyModel:
            def transcribe(self, path: str, **kwargs):  # type: ignore[no-untyped-def]
                nonlocal calls
                calls += 1
                return [], FakeInfo()

        def on_progress(completed: int, total: int) -> None:
            nonlocal cancelled
            self.assertEqual((1, 3), (completed, total))
            cancelled = True

        with tempfile.TemporaryDirectory() as temp_dir:
            audio_path = Path(temp_dir) / "source.wav"
            write_silent_wav(audio_path, 60.0)

            with self.assertRaises(concurrent.futures.CancelledError):
                decode_chunked_timed_media(
                    str(audio_path),
                    EmptyModel(),
                    duration_seconds=60.0,
                    progress_callback=on_progress,
                    cancellation_check=lambda: cancelled,
                )

        self.assertEqual(1, calls)

    def test_attributed_chunks_job_loads_one_model_and_reports_each_window(
        self,
    ) -> None:
        class Word:
            def __init__(self, start: float, end: float, text: str) -> None:
                self.start = start
                self.end = end
                self.word = text

        texts = (" one", " two", " three")

        class WindowModel:
            def __init__(self) -> None:
                self.calls = 0

            def transcribe(self, path: str, **kwargs):  # type: ignore[no-untyped-def]
                index = self.calls
                self.calls += 1
                local_midpoint = 0.5 if index == 0 else 1.0
                word = Word(local_midpoint, local_midpoint + 0.2, texts[index])
                segment = types.SimpleNamespace(text=texts[index], words=[word])
                return [segment], FakeInfo()

        event_queue: queue.Queue[object] = queue.Queue()
        model = WindowModel()
        with tempfile.TemporaryDirectory() as temp_dir:
            audio_path = Path(temp_dir) / "source.wav"
            write_silent_wav(audio_path, 3.0)
            turn = SpeakerTurn(
                source="remote",
                started_at=10.0,
                ended_at=13.0,
                sample_rate=100,
                pcm_bytes=b"",
                audio_path=str(audio_path),
                audio_start_seconds=0.0,
                audio_end_seconds=3.0,
                local_cluster_id=7,
            )

            with mock.patch(
                "pretty_listener.transcription._load_model",
                return_value=model,
            ) as load_model:
                results = transcribe_attributed_chunks_job(
                    [turn],
                    "turbo",
                    "cpu",
                    "int8",
                    0,
                    "job",
                    1,
                    "sample",
                    duration_seconds=3.0,
                    core_seconds=1.0,
                    context_seconds=0.5,
                    event_queue=event_queue,
                )

        load_model.assert_called_once_with(
            "turbo", "cpu", "int8", 0, model_path=None
        )
        self.assertEqual(3, model.calls)
        self.assertEqual(["one two three"], [result.text for result in results])
        progress = [
            event
            for event in list(event_queue.queue)
            if isinstance(event, ProcessingProgress)
            and event.stage == "transcribing"
        ]
        self.assertEqual([0, 1, 2, 3], [event.completed_units for event in progress])

    def test_service_exposes_cooperative_chunk_cancellation(self) -> None:
        service = TranscriptionService(max_workers=1)
        executor = mock.Mock()
        future: concurrent.futures.Future[list[TranscriptionResult]] = (
            concurrent.futures.Future()
        )
        executor.submit.return_value = future
        service._executor = executor
        service._event_queue = queue.Queue()

        with mock.patch.object(service, "start"):
            returned = service.submit_attributed_chunks(
                [],
                dialog_id=1,
                job_id="cancel-job",
            )

        self.assertIs(future, returned)
        cancellation_event = executor.submit.call_args.args[-1]
        self.assertFalse(cancellation_event.is_set())
        self.assertTrue(service.cancel_attributed_chunks("cancel-job"))
        self.assertTrue(cancellation_event.is_set())
        future.set_result([])
        self.assertFalse(service.cancel_attributed_chunks("cancel-job"))

        service._executor = None

    def test_chunk_submit_failure_clears_and_sets_cancellation_event(self) -> None:
        service = TranscriptionService(max_workers=1)
        executor = mock.Mock()
        executor.submit.side_effect = RuntimeError("executor stopped")
        service._executor = executor
        service._event_queue = queue.Queue()

        with mock.patch.object(service, "start"):
            with self.assertRaisesRegex(RuntimeError, "executor stopped"):
                service.submit_attributed_chunks(
                    [],
                    dialog_id=1,
                    job_id="failed-job",
                )

        cancellation_event = executor.submit.call_args.args[-1]
        self.assertTrue(cancellation_event.is_set())
        self.assertFalse(service.cancel_attributed_chunks("failed-job"))
        self.assertEqual({}, service._chunk_cancellation_events)
        service._executor = None

    def test_service_stop_uses_cancellation_event_snapshot(self) -> None:
        service = TranscriptionService(max_workers=1)
        executor = mock.Mock()
        service._executor = executor
        set_jobs: list[str] = []

        class MutatingEvent:
            def __init__(self, job_id: str) -> None:
                self.job_id = job_id

            def set(self) -> None:
                set_jobs.append(self.job_id)
                if self.job_id == "first":
                    service._chunk_cancellation_events.pop("second", None)

        service._chunk_cancellation_events = {
            "first": MutatingEvent("first"),
            "second": MutatingEvent("second"),
        }

        service.stop()

        self.assertEqual(["first", "second"], set_jobs)
        self.assertEqual({}, service._chunk_cancellation_events)
        executor.shutdown.assert_called_once_with(
            wait=True,
            cancel_futures=True,
        )

    def test_nonblocking_stop_defers_manager_shutdown_until_worker_exit(self) -> None:
        service = TranscriptionService(max_workers=1)
        executor = mock.Mock()
        process = mock.Mock()
        join_started = threading.Event()
        allow_exit = threading.Event()
        manager_stopped = threading.Event()

        def join_worker() -> None:
            join_started.set()
            allow_exit.wait(timeout=2.0)

        process.join.side_effect = join_worker
        executor._processes = {1: process}
        event_manager = mock.Mock()
        event_manager.shutdown.side_effect = manager_stopped.set
        service._executor = executor
        service._event_manager = event_manager

        try:
            service.stop(wait=False, force=False)
            self.assertTrue(join_started.wait(timeout=1.0))
            event_manager.shutdown.assert_not_called()
        finally:
            allow_exit.set()

        self.assertTrue(manager_stopped.wait(timeout=1.0))
        event_manager.shutdown.assert_called_once_with()
        executor.shutdown.assert_called_once_with(
            wait=False,
            cancel_futures=True,
        )

    def test_turn_result_uses_whisper_segment_time_bounds(self) -> None:
        class TimedSegment:
            text = " timed "
            start = 0.4
            end = 1.6

        class TimedModel:
            def transcribe(self, path: str, **kwargs):  # type: ignore[no-untyped-def]
                return [TimedSegment()], FakeInfo()

        result = _transcribe_turn(
            SpeakerTurn(
                source="remote",
                started_at=10.0,
                ended_at=13.0,
                sample_rate=16_000,
                pcm_bytes=b"\0\0" * 48_000,
            ),
            TimedModel(),
        )

        self.assertEqual("timed", result.text)
        self.assertAlmostEqual(10.4, result.started_at)
        self.assertAlmostEqual(11.6, result.ended_at)

    def test_turn_transcription_keeps_whisper_text_context(self) -> None:
        calls: list[dict[str, object]] = []

        class ContextModel:
            def transcribe(self, path: str, **kwargs):  # type: ignore[no-untyped-def]
                calls.append(kwargs)
                return [FakeSegment()], FakeInfo()

        _transcribe_turn(
            SpeakerTurn(
                source="remote",
                started_at=0.0,
                ended_at=2.0,
                sample_rate=16_000,
                pcm_bytes=b"\0\0" * 32_000,
            ),
            ContextModel(),
        )

        self.assertTrue(calls[0]["condition_on_previous_text"])
        self.assertFalse(calls[0]["vad_filter"])
        self.assertEqual(2, calls[0]["beam_size"])

    def test_whole_media_words_are_attributed_to_speaker_turns(self) -> None:
        calls: list[dict[str, object]] = []

        class Word:
            def __init__(self, start: float, end: float, word: str) -> None:
                self.start = start
                self.end = end
                self.word = word

        class Segment:
            text = " Hello there. Hi"
            start = 0.2
            end = 2.4
            words = [
                Word(0.2, 0.8, " Hello"),
                Word(0.9, 1.5, " there."),
                Word(2.1, 2.4, " Hi"),
            ]

        class WordModel:
            def transcribe(self, path: str, **kwargs):  # type: ignore[no-untyped-def]
                calls.append(kwargs)
                return [Segment()], FakeInfo()

        turns = [
            SpeakerTurn(
                source="remote",
                started_at=10.0,
                ended_at=12.0,
                sample_rate=16_000,
                pcm_bytes=b"",
                audio_path="/tmp/media.wav",
                audio_start_seconds=0.0,
                audio_end_seconds=2.0,
                local_cluster_id=1,
                clustering_voiceprint=[1.0, 0.0],
            ),
            SpeakerTurn(
                source="remote",
                started_at=12.0,
                ended_at=14.0,
                sample_rate=16_000,
                pcm_bytes=b"",
                audio_path="/tmp/media.wav",
                audio_start_seconds=2.0,
                audio_end_seconds=4.0,
                local_cluster_id=2,
                clustering_voiceprint=[0.0, 1.0],
            ),
        ]

        results = _transcribe_attributed_media(turns, WordModel())

        self.assertEqual(["Hello there.", "Hi"], [result.text for result in results])
        self.assertEqual([1, 2], [result.local_cluster_id for result in results])
        self.assertAlmostEqual(10.2, results[0].started_at)
        self.assertAlmostEqual(12.4, results[1].ended_at)
        self.assertTrue(calls[0]["word_timestamps"])
        self.assertTrue(calls[0]["condition_on_previous_text"])
        self.assertEqual(2, calls[0]["beam_size"])

    def test_timed_word_decode_is_reused_across_speaker_timelines(self) -> None:
        calls: list[dict[str, object]] = []

        class Word:
            def __init__(self, start: float, end: float, text: str) -> None:
                self.start = start
                self.end = end
                self.word = text

        class Segment:
            text = " Hello there tail"
            words = [
                Word(0.2, 0.8, " Hello"),
                Word(1.2, 1.8, " there"),
                Word(3.6, 3.9, " tail"),
            ]

        class WordModel:
            def transcribe(self, path: str, **kwargs):  # type: ignore[no-untyped-def]
                calls.append(kwargs)
                return [Segment()], FakeInfo()

        transcript = decode_timed_media(
            "/tmp/media.wav",
            WordModel(),
            duration_seconds=4.0,
        )
        transcript = TimedWordTranscript.from_dict(transcript.to_dict())
        one_speaker = [
            SpeakerTurn(
                source="remote",
                started_at=10.0,
                ended_at=14.0,
                sample_rate=16_000,
                pcm_bytes=b"",
                audio_path="/tmp/media.wav",
                audio_start_seconds=0.0,
                audio_end_seconds=4.0,
                local_cluster_id=1,
            )
        ]
        two_speakers = [
            SpeakerTurn(
                source="remote",
                started_at=10.0 + index,
                ended_at=11.0 + index,
                sample_rate=16_000,
                pcm_bytes=b"",
                audio_path="/tmp/media.wav",
                audio_start_seconds=float(index),
                audio_end_seconds=float(index + 1),
                local_cluster_id=7 + index,
            )
            for index in range(2)
        ]

        first_results = attribute_timed_media(one_speaker, transcript)
        second_results = attribute_timed_media(two_speakers, transcript)

        self.assertEqual(1, len(calls))
        self.assertEqual(
            ["Hello there", "tail"], [result.text for result in first_results]
        )
        self.assertEqual([1, 1], [result.local_cluster_id for result in first_results])
        self.assertEqual(
            ["Hello", "there", "tail"],
            [result.text for result in second_results],
        )
        self.assertEqual(
            [7, 8, None],
            [result.local_cluster_id for result in second_results],
        )
        self.assertEqual(
            " ".join(result.text for result in first_results),
            " ".join(result.text for result in second_results),
        )
        self.assertEqual(
            transcript.recognized_at,
            second_results[0].recognized_at,
        )

    def test_timed_word_attribution_rejects_a_different_audio_file(self) -> None:
        transcript = TimedWordTranscript.from_dict(
            {
                "schema_version": 1,
                "audio_path": "/tmp/first.wav",
                "duration_seconds": 1.0,
                "recognized_at": 3.0,
                "language": "en",
                "language_probability": 0.9,
                "words": [
                    {"started_at": 0.1, "ended_at": 0.5, "text": " hello"}
                ],
            }
        )
        turn = SpeakerTurn(
            source="remote",
            started_at=0.0,
            ended_at=1.0,
            sample_rate=16_000,
            pcm_bytes=b"",
            audio_path="/tmp/second.wav",
            audio_start_seconds=0.0,
            audio_end_seconds=1.0,
        )

        with self.assertRaisesRegex(ValueError, "different audio files"):
            attribute_timed_media([turn], transcript)

    def test_service_submits_a_reusable_timed_media_decode(self) -> None:
        class Word:
            start = 0.1
            end = 0.5
            word = " reusable"

        class Segment:
            text = " reusable"
            words = [Word()]

        class WordModel:
            def transcribe(self, path: str, **kwargs):  # type: ignore[no-untyped-def]
                return [Segment()], FakeInfo()

        service = TranscriptionService(
            model_size="tiny",
            device="cpu",
            compute_type="int8",
            max_workers=1,
            transcribe_fn=fake_transcribe,
        )
        try:
            with mock.patch(
                "pretty_listener.transcription._load_model",
                return_value=WordModel(),
            ) as load_model:
                transcript = service.submit_timed_media_decode(
                    "/tmp/media.wav", 1.0
                ).result()
        finally:
            service.stop()

        self.assertEqual([" reusable"], [word.text for word in transcript.words])
        load_model.assert_called_once_with(
            "tiny", "cpu", "int8", 0, model_path=None
        )

    def test_whole_media_keeps_far_hallucination_as_unknown(self) -> None:
        class Word:
            start = 3.0
            end = 3.2
            word = " phantom"

        class Segment:
            text = " phantom"
            words = [Word()]

        class WordModel:
            def transcribe(self, path: str, **kwargs):  # type: ignore[no-untyped-def]
                return [Segment()], FakeInfo()

        turn = SpeakerTurn(
            source="remote",
            started_at=10.0,
            ended_at=11.0,
            sample_rate=16_000,
            pcm_bytes=b"",
            audio_path="/tmp/media.wav",
            audio_start_seconds=0.0,
            audio_end_seconds=1.0,
            local_cluster_id=1,
            clustering_voiceprint=[1.0, 0.0],
        )

        results = _transcribe_attributed_media(
            [turn],
            WordModel(),
            duration_seconds=4.0,
        )

        self.assertEqual(["phantom"], [result.text for result in results])
        self.assertIsNone(results[0].local_cluster_id)
        self.assertIsNone(results[0].clustering_voiceprint)
        self.assertFalse(results[0].allow_context_speaker_assignment)
        self.assertAlmostEqual(13.0, results[0].started_at)

    def test_whole_media_recovers_quiet_word_chain_into_known_turn(self) -> None:
        class Word:
            def __init__(self, start: float, end: float, word: str) -> None:
                self.start = start
                self.end = end
                self.word = word

        class Segment:
            text = " All right. Continue"
            words = [
                Word(1.2, 1.6, " All"),
                Word(1.6, 2.0, " right."),
                Word(3.1, 3.5, " Continue"),
            ]

        class WordModel:
            def transcribe(self, path: str, **kwargs):  # type: ignore[no-untyped-def]
                return [Segment()], FakeInfo()

        turn = SpeakerTurn(
            source="remote",
            started_at=13.0,
            ended_at=14.0,
            sample_rate=16_000,
            pcm_bytes=b"",
            audio_path="/tmp/media.wav",
            audio_start_seconds=3.0,
            audio_end_seconds=4.0,
            local_cluster_id=7,
            clustering_voiceprint=[1.0, 0.0],
        )

        results = _transcribe_attributed_media(
            [turn],
            WordModel(),
            duration_seconds=4.0,
        )

        self.assertEqual(["All right. Continue"], [result.text for result in results])
        self.assertEqual([7], [result.local_cluster_id for result in results])
        self.assertTrue(results[0].allow_context_speaker_assignment)

    def test_whole_media_group_uses_strongest_turn_voiceprint(self) -> None:
        class Word:
            def __init__(self, start: float, end: float, word: str) -> None:
                self.start = start
                self.end = end
                self.word = word

        class Segment:
            text = " Hello again"
            words = [Word(0.2, 0.8, " Hello"), Word(1.2, 1.8, " again")]

        class WordModel:
            def transcribe(self, path: str, **kwargs):  # type: ignore[no-untyped-def]
                return [Segment()], FakeInfo()

        turns = [
            SpeakerTurn(
                source="remote",
                started_at=10.0,
                ended_at=11.0,
                sample_rate=16_000,
                pcm_bytes=b"",
                audio_path="/tmp/media.wav",
                audio_start_seconds=0.0,
                audio_end_seconds=1.0,
                local_cluster_id=4,
                clustering_voiceprint=[1.0, 0.0],
                voiceprint_window_count=1,
            ),
            SpeakerTurn(
                source="remote",
                started_at=11.0,
                ended_at=12.0,
                sample_rate=16_000,
                pcm_bytes=b"",
                audio_path="/tmp/media.wav",
                audio_start_seconds=1.0,
                audio_end_seconds=2.0,
                local_cluster_id=4,
                clustering_voiceprint=[0.8, 0.2],
                voiceprint_window_count=3,
                speech_duration=1.0,
                is_confident_voiceprint=True,
            ),
        ]

        results = _transcribe_attributed_media(turns, WordModel())

        self.assertEqual(1, len(results))
        self.assertEqual([0.8, 0.2], results[0].clustering_voiceprint)
        quality = results[0].voiceprint_quality
        self.assertIsNotNone(quality)
        assert quality is not None
        self.assertTrue(quality["is_confident_voiceprint"])

    def test_whole_media_rejects_inconsistent_timeline_origins(self) -> None:
        turns = [
            SpeakerTurn(
                source="remote",
                started_at=10.0,
                ended_at=11.0,
                sample_rate=16_000,
                pcm_bytes=b"",
                audio_path="/tmp/media.wav",
                audio_start_seconds=0.0,
                audio_end_seconds=1.0,
            ),
            SpeakerTurn(
                source="remote",
                started_at=12.5,
                ended_at=13.5,
                sample_rate=16_000,
                pcm_bytes=b"",
                audio_path="/tmp/media.wav",
                audio_start_seconds=2.0,
                audio_end_seconds=3.0,
            ),
        ]

        with self.assertRaisesRegex(ValueError, "timeline origins"):
            _transcribe_attributed_media(turns, mock.Mock())

    def test_whole_media_without_word_times_falls_back_to_turns(self) -> None:
        class Segment:
            text = "combined segment"
            words = None

        class NoWordModel:
            def transcribe(self, path: str, **kwargs):  # type: ignore[no-untyped-def]
                return [Segment()], FakeInfo()

        turns = [
            SpeakerTurn(
                source="remote",
                started_at=float(index),
                ended_at=float(index + 1),
                sample_rate=16_000,
                pcm_bytes=b"",
                audio_path="/tmp/media.wav",
                audio_start_seconds=float(index),
                audio_end_seconds=float(index + 1),
                local_cluster_id=index + 1,
            )
            for index in range(2)
        ]
        fallback_results = [
            TranscriptionResult(
                source="remote",
                started_at=turn.started_at,
                ended_at=turn.ended_at,
                recognized_at=3.0,
                language="en",
                language_probability=1.0,
                text=f"turn {index}",
                local_cluster_id=turn.local_cluster_id,
            )
            for index, turn in enumerate(turns, start=1)
        ]

        with (
            mock.patch(
                "pretty_listener.transcription._load_model",
                return_value=NoWordModel(),
            ),
            mock.patch(
                "pretty_listener.transcription._transcribe_turn",
                side_effect=fallback_results,
            ) as transcribe_turn,
        ):
            results = transcribe_attributed_media_job(
                turns,
                "turbo",
                "cpu",
                "int8",
                0,
                "job",
                1,
                "sample",
                duration_seconds=2.0,
            )

        self.assertEqual(fallback_results, results)
        self.assertEqual(2, transcribe_turn.call_count)

    def test_whisper_model_path_requires_core_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            model_dir = Path(temp_dir)
            self.assertFalse(_whisper_model_path_has_required_files(model_dir))

            for filename in ("config.json", "model.bin", "tokenizer.json"):
                (model_dir / filename).touch()
            self.assertFalse(_whisper_model_path_has_required_files(model_dir))
            (model_dir / "model.bin").write_bytes(b"weights")
            for filename in ("config.json", "tokenizer.json"):
                (model_dir / filename).write_text("{}", encoding="utf-8")
            metadata = model_dir / ".cache" / "huggingface" / "download" / "model.bin.metadata"
            metadata.parent.mkdir(parents=True)
            metadata.write_text("commit\n" + hashlib.sha256(b"weights").hexdigest() + "\n0\n")

            self.assertTrue(_whisper_model_path_has_required_files(model_dir))
            (model_dir / "model.bin").write_bytes(b"weight")
            self.assertFalse(_whisper_model_path_has_required_files(model_dir))

    def test_service_uses_mocked_worker(self) -> None:
        service = TranscriptionService(
            model_size="small",
            device="cpu",
            compute_type="int8",
            max_workers=1,
            transcribe_fn=fake_transcribe,
        )
        batch = AudioBatch(
            source="self",
            started_at=1.0,
            ended_at=2.0,
            sample_rate=16_000,
            pcm_bytes=b"\x00" * 960,
            device_name="mic",
        )

        try:
            result = service.submit(batch).result(timeout=3)
        finally:
            service.stop()

        self.assertEqual("small/cpu/int8", result.text)
        self.assertEqual("self", result.source)
        self.assertEqual("mic", result.device_name)

    def test_temp_wav_can_be_removed_after_worker_finishes(self) -> None:
        batch = AudioBatch(
            source="remote",
            started_at=1.0,
            ended_at=2.0,
            sample_rate=16_000,
            pcm_bytes=b"\x00" * 960,
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir) / "segment.wav"
            with mock.patch("tempfile.NamedTemporaryFile") as named_temp:
                handle = mock.Mock()
                handle.name = str(temp_path)
                named_temp.return_value = handle
                path = _write_temp_wav(batch)

            self.assertTrue(path.exists())
            path.unlink(missing_ok=True)
            self.assertFalse(path.exists())

    def test_temp_wav_reads_only_referenced_media_turn(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "source.wav"
            samples = (
                b"\x01\x00" * 16_000
                + b"\x02\x00" * 16_000
                + b"\x03\x00" * 16_000
            )
            with wave.open(str(source_path), "wb") as source:
                source.setnchannels(1)
                source.setsampwidth(2)
                source.setframerate(16_000)
                source.writeframes(samples)
            turn = SpeakerTurn(
                source="remote",
                started_at=10.0,
                ended_at=11.0,
                sample_rate=16_000,
                pcm_bytes=b"",
                audio_path=str(source_path),
                audio_start_seconds=1.0,
                audio_end_seconds=2.0,
            )

            path = _write_temp_wav(turn)
            try:
                with wave.open(str(path), "rb") as segment:
                    extracted = segment.readframes(segment.getnframes())
            finally:
                path.unlink(missing_ok=True)

        self.assertEqual(b"\x02\x00" * 16_000, extracted)

    def test_live_remote_batch_streams_turn_results(self) -> None:
        event_queue: queue.Queue[object] = queue.Queue()
        batch = AudioBatch(
            source="remote",
            started_at=10.0,
            ended_at=12.0,
            sample_rate=16_000,
            pcm_bytes=b"\x00\x00" * 32_000,
            device_name="monitor",
        )

        with (
            mock.patch("pretty_listener.transcription._load_model", return_value=FakeModel()),
            mock.patch("pretty_listener.transcription.SpeakerTurnAnalyzer") as analyzer_cls,
        ):
            analyzer_cls.return_value.analyze.return_value = [
                SpeakerTurn(
                    source="remote",
                    started_at=10.0,
                    ended_at=12.0,
                    sample_rate=16_000,
                    pcm_bytes=b"\x00\x00" * 32_000,
                    device_name="monitor",
                    speaker_voiceprint=[1.0, 0.0],
                    local_cluster_id=1,
                )
            ]

            result = transcribe_batch(
                batch,
                model_size="small",
                device="cpu",
                compute_type="int8",
                job_id="live-1",
                dialog_id=5,
                event_queue=event_queue,
            )

        events: list[object] = []
        while not event_queue.empty():
            events.append(event_queue.get_nowait())

        self.assertEqual(["live text"], [row.text for row in result])
        self.assertTrue(any(isinstance(event, SpeakerAssignmentPlan) for event in events))
        turn_events = [
            event for event in events if isinstance(event, TranscribedTurnResult)
        ]
        self.assertEqual(1, len(turn_events))
        self.assertEqual(5, turn_events[0].dialog_id)
        self.assertEqual("live text", turn_events[0].result.text)

    def test_live_attributed_job_decodes_whole_batch_once_then_attributes(self) -> None:
        event_queue: queue.Queue[object] = queue.Queue()
        batch = AudioBatch(
            source="remote",
            started_at=10.0,
            ended_at=12.0,
            sample_rate=100,
            pcm_bytes=b"\0\0" * 200,
            device_name="monitor",
        )
        turns = [
            SpeakerTurn(
                source="remote",
                started_at=10.0 + index,
                ended_at=11.0 + index,
                sample_rate=100,
                pcm_bytes=b"\0\0" * 100,
                device_name="monitor",
                local_cluster_id=index + 1,
            )
            for index in range(2)
        ]
        decoded_paths: list[str] = []

        def decode(path: str, model: object, *, duration_seconds: float):
            decoded_paths.append(path)
            self.assertEqual(2.0, duration_seconds)
            return TimedWordTranscript(
                audio_path=path,
                duration_seconds=duration_seconds,
                words=(
                    TimedWordToken(0.2, 0.6, " first"),
                    TimedWordToken(1.2, 1.6, " second"),
                ),
                recognized_at=20.0,
                language="en",
                language_probability=0.9,
            )

        with (
            mock.patch(
                "pretty_listener.transcription._load_model",
                return_value=object(),
            ) as load,
            mock.patch(
                "pretty_listener.transcription.decode_timed_media",
                side_effect=decode,
            ) as timed_decode,
            mock.patch("pretty_listener.transcription._transcribe_turn") as exact_turn,
        ):
            results = transcribe_live_attributed_job(
                batch,
                turns,
                "turbo",
                "cpu",
                "int8",
                0,
                "live-job",
                7,
                "remote: monitor",
                event_queue,
            )

        self.assertEqual(["first", "second"], [result.text for result in results])
        self.assertEqual([1, 2], [result.local_cluster_id for result in results])
        self.assertEqual([10.2, 11.2], [result.started_at for result in results])
        load.assert_called_once_with("turbo", "cpu", "int8", 0, model_path=None)
        timed_decode.assert_called_once()
        exact_turn.assert_not_called()
        self.assertEqual(1, len(decoded_paths))
        self.assertFalse(Path(decoded_paths[0]).exists())
        events: list[object] = []
        while not event_queue.empty():
            events.append(event_queue.get_nowait())
        self.assertFalse(any(isinstance(event, TranscribedTurnResult) for event in events))
        progress = [
            event for event in events if isinstance(event, ProcessingProgress)
        ]
        self.assertEqual("done", progress[-1].stage)

    def test_live_attributed_job_falls_back_atomically_on_missing_word_times(self) -> None:
        event_queue: queue.Queue[object] = queue.Queue()
        batch = AudioBatch(
            source="remote",
            started_at=30.0,
            ended_at=32.0,
            sample_rate=100,
            pcm_bytes=b"\0\0" * 200,
        )
        turns = [
            SpeakerTurn(
                source="remote",
                started_at=30.0 + index,
                ended_at=31.0 + index,
                sample_rate=100,
                pcm_bytes=b"",
                local_cluster_id=index,
            )
            for index in range(2)
        ]

        def exact(turn: SpeakerTurn, model: object) -> TranscriptionResult:
            return TranscriptionResult(
                source=turn.source,
                started_at=turn.started_at,
                ended_at=turn.ended_at,
                recognized_at=40.0,
                language="en",
                language_probability=1.0,
                text=f"turn {turn.local_cluster_id}",
                local_cluster_id=turn.local_cluster_id,
            )

        with (
            mock.patch("pretty_listener.transcription._load_model", return_value=object()),
            mock.patch(
                "pretty_listener.transcription.decode_timed_media",
                side_effect=_WordTimestampsUnavailable("missing"),
            ) as timed_decode,
            mock.patch(
                "pretty_listener.transcription._transcribe_turn",
                side_effect=exact,
            ) as exact_turn,
        ):
            results = transcribe_live_attributed_job(
                batch,
                turns,
                "turbo",
                "cpu",
                "int8",
                0,
                "live-fallback",
                8,
                "",
                event_queue,
            )

        timed_decode.assert_called_once()
        self.assertEqual(2, exact_turn.call_count)
        referenced = [call.args[0] for call in exact_turn.call_args_list]
        self.assertEqual([0.0, 1.0], [turn.audio_start_seconds for turn in referenced])
        self.assertEqual([1.0, 2.0], [turn.audio_end_seconds for turn in referenced])
        self.assertEqual(["turn 0", "turn 1"], [result.text for result in results])
        queued: list[object] = []
        while not event_queue.empty():
            queued.append(event_queue.get_nowait())
        self.assertFalse(any(isinstance(event, TranscribedTurnResult) for event in queued))

    def test_live_attributed_job_does_not_fallback_on_general_decode_error(self) -> None:
        batch = AudioBatch(
            source="remote",
            started_at=0.0,
            ended_at=1.0,
            sample_rate=100,
            pcm_bytes=b"\0\0" * 100,
        )
        turn = SpeakerTurn(
            source="remote",
            started_at=0.0,
            ended_at=1.0,
            sample_rate=100,
            pcm_bytes=b"\0\0" * 100,
        )

        with (
            mock.patch("pretty_listener.transcription._load_model", return_value=object()),
            mock.patch(
                "pretty_listener.transcription.decode_timed_media",
                side_effect=RuntimeError("decode failed"),
            ),
            mock.patch("pretty_listener.transcription._transcribe_turn") as exact_turn,
        ):
            with self.assertRaisesRegex(RuntimeError, "decode failed"):
                transcribe_live_attributed_job(
                    batch,
                    [turn],
                    "turbo",
                    "cpu",
                    "int8",
                    0,
                    "live-failed",
                    9,
                    "",
                )

        exact_turn.assert_not_called()

    def test_live_attributed_fallback_failure_publishes_no_partial_results(self) -> None:
        event_queue: queue.Queue[object] = queue.Queue()
        batch = AudioBatch(
            source="remote",
            started_at=0.0,
            ended_at=2.0,
            sample_rate=100,
            pcm_bytes=b"\0\0" * 200,
        )
        turns = [
            SpeakerTurn(
                source="remote",
                started_at=float(index),
                ended_at=float(index + 1),
                sample_rate=100,
                pcm_bytes=b"\0\0" * 100,
            )
            for index in range(2)
        ]
        first = TranscriptionResult(
            source="remote",
            started_at=0.0,
            ended_at=1.0,
            recognized_at=3.0,
            language="en",
            language_probability=1.0,
            text="first",
        )

        with (
            mock.patch("pretty_listener.transcription._load_model", return_value=object()),
            mock.patch(
                "pretty_listener.transcription.decode_timed_media",
                side_effect=_WordTimestampsUnavailable("missing"),
            ),
            mock.patch(
                "pretty_listener.transcription._transcribe_turn",
                side_effect=[first, RuntimeError("second failed")],
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "second failed"):
                transcribe_live_attributed_job(
                    batch,
                    turns,
                    "turbo",
                    "cpu",
                    "int8",
                    0,
                    "live-atomic",
                    10,
                    "",
                    event_queue,
                )

        queued: list[object] = []
        while not event_queue.empty():
            queued.append(event_queue.get_nowait())
        self.assertFalse(any(isinstance(event, TranscribedTurnResult) for event in queued))
        self.assertFalse(
            any(
                isinstance(event, ProcessingProgress) and event.stage == "done"
                for event in queued
            )
        )

    def test_service_submits_one_atomic_live_attributed_job(self) -> None:
        service = TranscriptionService(
            model_size="turbo",
            max_workers=1,
            transcribe_fn=fake_transcribe,
        )
        executor = mock.Mock()
        future: concurrent.futures.Future[list[TranscriptionResult]] = (
            concurrent.futures.Future()
        )
        executor.submit.return_value = future
        service._executor = executor
        batch = AudioBatch("remote", 0.0, 1.0, 100, b"\0\0" * 100)
        turn = SpeakerTurn("remote", 0.0, 1.0, 100, b"\0\0" * 100)

        returned = service.submit_live_attributed(
            batch,
            [turn],
            dialog_id=3,
            job_id="live-service",
            label="remote",
        )

        self.assertIs(future, returned)
        args = executor.submit.call_args.args
        self.assertIs(transcribe_live_attributed_job, args[0])
        self.assertIs(batch, args[1])
        self.assertEqual([turn], args[2])
        self.assertEqual("turbo", args[3])
        self.assertEqual("live-service", args[7])
        self.assertEqual(3, args[8])
        service._executor = None

    def test_live_service_hard_caps_workers_without_changing_file_limit(self) -> None:
        live = TranscriptionService(
            model_size="turbo",
            max_workers=8,
            transcribe_fn=fake_transcribe,
            live_mode=True,
        )
        file_service = TranscriptionService(
            model_size="turbo",
            max_workers=8,
            transcribe_fn=fake_transcribe,
            live_mode=False,
        )

        self.assertTrue(live.live_mode)
        self.assertEqual(1, live.max_workers)
        self.assertFalse(file_service.live_mode)
        self.assertEqual(8, file_service.max_workers)

    def test_worker_count_is_memory_safe_by_model(self) -> None:
        self.assertEqual(
            ("tiny", "base", "small", "medium", "turbo", "parakeet", "large"),
            MODEL_CHOICES,
        )
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch("pretty_listener.config.os.cpu_count", return_value=16),
        ):
            self.assertEqual(
                1,
                memory_safe_worker_count(
                    "medium",
                    available_memory_mb_value=16 * 1024,
                ),
            )
            self.assertEqual(
                3,
                memory_safe_worker_count(
                    "small",
                    available_memory_mb_value=16 * 1024,
                ),
            )
            self.assertEqual(
                1,
                memory_safe_worker_count(
                    "medium",
                    available_memory_mb_value=2 * 1024,
                ),
            )
            self.assertEqual(
                1,
                memory_safe_worker_count(
                    "turbo",
                    available_memory_mb_value=16 * 1024,
                ),
            )
            self.assertEqual(
                1,
                memory_safe_worker_count(
                    "parakeet",
                    available_memory_mb_value=16 * 1024,
                ),
            )
            self.assertEqual(
                1,
                memory_safe_worker_count(
                    "large",
                    available_memory_mb_value=16 * 1024,
                ),
            )
            self.assertEqual(
                1,
                memory_safe_worker_count(
                    "small",
                    available_memory_mb_value=16 * 1024,
                    runtime=WhisperRuntime(device="cuda", compute_type="float16"),
                ),
            )

    def test_worker_count_env_override_is_upper_limit(self) -> None:
        with (
            mock.patch.dict(
                os.environ,
                {"PRETTY_LISTENER_TRANSCRIPTION_WORKERS": "2"},
                clear=True,
            ),
            mock.patch("pretty_listener.config.os.cpu_count", return_value=16),
        ):
            self.assertEqual(
                2,
                memory_safe_worker_count(
                    "small",
                    available_memory_mb_value=16 * 1024,
                ),
            )
            self.assertEqual(
                1,
                memory_safe_worker_count(
                    "medium",
                    available_memory_mb_value=16 * 1024,
                ),
            )

    def test_worker_count_user_limit_is_upper_limit(self) -> None:
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch("pretty_listener.config.os.cpu_count", return_value=16),
            mock.patch("pretty_listener.config.available_memory_mb", return_value=16 * 1024),
        ):
            self.assertEqual(2, transcription_worker_count("small", user_limit=2))
            self.assertEqual(8, transcription_worker_count("medium", user_limit=8))
            self.assertEqual(1, transcription_worker_count("parakeet", user_limit=8))
            self.assertEqual(
                1,
                transcription_worker_count(
                    "small",
                    runtime=WhisperRuntime(
                        device="cuda",
                        compute_type="float16",
                    ),
                    user_limit=8,
                ),
            )

    def test_transcription_service_defensively_caps_cuda_to_one_worker(self) -> None:
        service = TranscriptionService(
            model_size="small",
            runtime=WhisperRuntime(
                device="cuda",
                compute_type="float16",
                device_index=0,
            ),
            max_workers=8,
        )

        self.assertEqual(1, service.max_workers)

    def test_worker_count_unsafe_env_uses_cpu_based_parallelism(self) -> None:
        with (
            mock.patch.dict(
                os.environ,
                {"PRETTY_LISTENER_ALLOW_UNSAFE_WORKERS": "1"},
                clear=True,
            ),
            mock.patch("pretty_listener.config.os.cpu_count", return_value=16),
        ):
            self.assertEqual(8, transcription_worker_count("medium"))
            self.assertEqual(1, transcription_worker_count("parakeet"))

    def test_socks_proxy_scheme_is_normalized_for_huggingface(self) -> None:
        environ = {
            "ALL_PROXY": "socks://127.0.0.1:12334/",
            "HTTPS_PROXY": "http://127.0.0.1:12334",
        }

        changes = normalize_proxy_environment(environ)

        self.assertEqual("socks5://127.0.0.1:12334/", environ["ALL_PROXY"])
        self.assertEqual("http://127.0.0.1:12334", environ["HTTPS_PROXY"])
        self.assertEqual(
            {
                "ALL_PROXY": (
                    "socks://127.0.0.1:12334/",
                    "socks5://127.0.0.1:12334/",
                )
            },
            changes,
        )

    def test_huggingface_token_uses_supported_env_names(self) -> None:
        self.assertEqual(
            "hf_primary",
            huggingface_token(
                {
                    "HF_TOKEN": " hf_primary ",
                    "HUGGINGFACE_HUB_TOKEN": "hf_secondary",
                }
            ),
        )
        self.assertEqual(
            "hf_secondary",
            huggingface_token({"HUGGINGFACE_HUB_TOKEN": "hf_secondary"}),
        )
        self.assertIsNone(huggingface_token({}))

    def test_huggingface_endpoint_can_use_pretty_listener_override(self) -> None:
        self.assertEqual(
            "https://mirror.example",
            huggingface_endpoint({"PRETTY_LISTENER_HF_ENDPOINT": "https://mirror.example/"}),
        )
        self.assertEqual(
            "https://hf.example",
            huggingface_endpoint(
                {
                    "PRETTY_LISTENER_HF_ENDPOINT": "https://mirror.example/",
                    "HF_ENDPOINT": "https://hf.example/",
                }
            ),
        )

    def test_huggingface_resolve_url_uses_configured_endpoint(self) -> None:
        with mock.patch.dict(
            os.environ,
            {"PRETTY_LISTENER_HF_ENDPOINT": "https://mirror.example"},
            clear=True,
        ):
            url = _huggingface_resolve_url("org/model", "dir/model file.gguf")

        self.assertEqual(
            "https://mirror.example/org/model/resolve/main/dir/model%20file.gguf",
            url,
        )

    def test_huggingface_download_mode_supports_direct_override(self) -> None:
        self.assertEqual(
            "direct",
            huggingface_download_mode({"PRETTY_LISTENER_HF_DOWNLOAD_MODE": "direct"}),
        )
        self.assertEqual(
            "auto",
            huggingface_download_mode({"PRETTY_LISTENER_HF_DOWNLOAD_MODE": "weird"}),
        )

    def test_resolve_runtime_falls_back_to_cpu_when_cuda_unavailable(self) -> None:
        with (
            mock.patch(
                "pretty_listener.transcription._probe_cuda_runtime",
                return_value=CudaRuntimeProbe(
                    0,
                    error="CTranslate2 reports no visible CUDA devices",
                ),
            ),
            mock.patch("pretty_listener.transcription._query_cuda_devices", return_value=[]),
            mock.patch(
                "pretty_listener.transcription._unsupported_gpu_summary",
                return_value=None,
            ),
        ):
            runtime = resolve_whisper_runtime("small")

        self.assertEqual("cpu", runtime.device)
        self.assertEqual("int8", runtime.compute_type)
        self.assertEqual(0, runtime.device_index)
        self.assertEqual("CPU · int8", runtime.label)

    def test_forced_cpu_runtime(self) -> None:
        runtime = resolve_whisper_runtime("large", "cpu")

        self.assertEqual("cpu", runtime.device)
        self.assertEqual("int8", runtime.compute_type)
        self.assertEqual("CPU · int8", runtime.label)

    def test_resolve_runtime_uses_largest_cuda_gpu_and_float16(self) -> None:
        with (
            mock.patch(
                "pretty_listener.transcription._probe_cuda_runtime",
                return_value=CudaRuntimeProbe(2, compute_type="float16"),
            ),
            mock.patch(
                "pretty_listener.transcription._query_cuda_devices",
                return_value=[
                    CudaDeviceInfo(
                        index=0,
                        name="Small GPU",
                        memory_total_mb=8_192,
                        uuid="GPU-small",
                        physical_index=0,
                    ),
                    CudaDeviceInfo(
                        index=1,
                        name="Big GPU",
                        memory_total_mb=24_576,
                        uuid="GPU-big",
                        physical_index=1,
                    ),
                ],
            ),
            mock.patch(
                "pretty_listener.transcription._query_cuda_logical_uuids",
                return_value=["GPU-small", "GPU-big"],
            ),
        ):
            runtime = resolve_whisper_runtime("large")

        self.assertEqual("cuda", runtime.device)
        self.assertEqual("float16", runtime.compute_type)
        self.assertEqual(1, runtime.device_index)
        self.assertEqual("CUDA: Big GPU · float16", runtime.label)

    def test_auto_prefers_free_vram_over_a_larger_busy_gpu(self) -> None:
        probe = CudaRuntimeProbe(
            2,
            compute_type="float16",
            supported_compute_types=frozenset({"float16", "int8_float16"}),
        )
        physical_devices = [
            CudaDeviceInfo(
                0,
                "Large but busy GPU",
                24_576,
                uuid="GPU-busy",
                physical_index=0,
                memory_free_mb=1_024,
            ),
            CudaDeviceInfo(
                1,
                "Smaller free GPU",
                12_288,
                uuid="GPU-free",
                physical_index=1,
                memory_free_mb=11_500,
            ),
        ]
        with (
            mock.patch(
                "pretty_listener.transcription._probe_cuda_runtime",
                return_value=probe,
            ),
            mock.patch(
                "pretty_listener.transcription._query_cuda_devices",
                return_value=physical_devices,
            ),
            mock.patch(
                "pretty_listener.transcription._query_cuda_logical_uuids",
                return_value=["GPU-busy", "GPU-free"],
            ),
        ):
            runtime = resolve_whisper_runtime("large", "auto")

        self.assertEqual("cuda", runtime.device)
        self.assertEqual(1, runtime.device_index)
        self.assertEqual("float16", runtime.compute_type)
        self.assertIn("Smaller free GPU", runtime.label)

    def test_auto_uses_cpu_when_even_quantized_model_cannot_fit_free_vram(
        self,
    ) -> None:
        probe = CudaRuntimeProbe(
            1,
            compute_type="float16",
            supported_compute_types=frozenset({"float16", "int8_float16"}),
        )
        busy = CudaDeviceInfo(
            0,
            "Busy GPU",
            24_576,
            physical_index=0,
            memory_free_mb=512,
        )
        with (
            mock.patch(
                "pretty_listener.transcription._probe_cuda_runtime",
                return_value=probe,
            ),
            mock.patch(
                "pretty_listener.transcription._query_cuda_devices",
                return_value=[busy],
            ),
        ):
            automatic = resolve_whisper_runtime("turbo", "auto")
            forced = resolve_whisper_runtime("turbo", "cuda", 0)

        self.assertEqual("cpu", automatic.device)
        self.assertIn("even the memory-saving", automatic.reason)
        self.assertEqual("cuda", forced.device)
        self.assertEqual("int8_float16", forced.compute_type)

    def test_forced_cuda_runtime_uses_selected_gpu(self) -> None:
        with (
            mock.patch(
                "pretty_listener.transcription._probe_cuda_runtime",
                return_value=CudaRuntimeProbe(2, compute_type="float16"),
            ),
            mock.patch(
                "pretty_listener.transcription._query_cuda_devices",
                return_value=[
                    CudaDeviceInfo(
                        index=0,
                        name="Small GPU",
                        memory_total_mb=8_192,
                        uuid="GPU-small",
                        physical_index=0,
                    ),
                    CudaDeviceInfo(
                        index=1,
                        name="Big GPU",
                        memory_total_mb=24_576,
                        uuid="GPU-big",
                        physical_index=1,
                    ),
                ],
            ),
            mock.patch(
                "pretty_listener.transcription._query_cuda_logical_uuids",
                return_value=["GPU-small", "GPU-big"],
            ),
        ):
            runtime = resolve_whisper_runtime("small", "cuda", 0)

        self.assertEqual("cuda", runtime.device)
        self.assertEqual(0, runtime.device_index)
        self.assertEqual("CUDA: Small GPU · float16", runtime.label)

    def test_list_whisper_devices_includes_cuda_and_unsupported(self) -> None:
        with (
            mock.patch(
                "pretty_listener.transcription._probe_cuda_runtime",
                return_value=CudaRuntimeProbe(1, compute_type="float16"),
            ),
            mock.patch(
                "pretty_listener.transcription._query_cuda_devices",
                return_value=[
                    CudaDeviceInfo(
                        index=0,
                        name="GPU",
                        memory_total_mb=12_288,
                        physical_index=0,
                    )
                ],
            ),
            mock.patch(
                "pretty_listener.transcription._unsupported_gpu_lines",
                return_value=["00:02.0 VGA compatible controller: Intel Graphics"],
            ),
        ):
            devices = list_whisper_devices()

        self.assertEqual(["auto", "cpu", "cuda:0", "unsupported:0"], [item.id for item in devices])
        self.assertTrue(devices[2].enabled)
        self.assertFalse(devices[-1].enabled)

    def test_nvidia_smi_gpu_is_disabled_when_ctranslate2_cuda_is_broken(self) -> None:
        with (
            mock.patch(
                "pretty_listener.transcription._probe_cuda_runtime",
                return_value=CudaRuntimeProbe(
                    0,
                    error=(
                        "CTranslate2 could not initialize CUDA: "
                        "RuntimeError: CUDA driver version is insufficient"
                    ),
                ),
            ),
            mock.patch(
                "pretty_listener.transcription._query_cuda_devices",
                return_value=[
                    CudaDeviceInfo(
                        index=0,
                        name="NVIDIA Example",
                        memory_total_mb=8_192,
                        physical_index=0,
                    )
                ],
            ),
            mock.patch(
                "pretty_listener.transcription._unsupported_gpu_lines",
                return_value=[],
            ),
        ):
            devices = list_whisper_devices()

        cuda = next(item for item in devices if item.device_mode == "cuda")
        self.assertFalse(cuda.enabled)
        self.assertIn("NVIDIA GPU was detected", cuda.reason)
        self.assertIn("driver version is insufficient", cuda.reason)
        self.assertIn("CUDA/cuBLAS", cuda.reason)

    def test_probe_cuda_runtime_preserves_compute_probe_error(self) -> None:
        class FakeCTranslate2:
            @staticmethod
            def get_cuda_device_count() -> int:
                return 1

            @staticmethod
            def get_supported_compute_types(device: str, device_index: int):
                self.assertEqual("cuda", device)
                self.assertEqual(0, device_index)
                raise RuntimeError("missing libcublas.so.12")

        with mock.patch.dict(sys.modules, {"ctranslate2": FakeCTranslate2()}):
            probe = _probe_cuda_runtime(0)

        self.assertEqual(1, probe.device_count)
        self.assertFalse(probe.available)
        self.assertIsNone(probe.compute_type)
        self.assertIn("missing libcublas.so.12", probe.error or "")

    def test_probe_cuda_runtime_supports_fp32_accumulation_on_older_gpu(self) -> None:
        class FakeCTranslate2:
            @staticmethod
            def get_cuda_device_count() -> int:
                return 1

            @staticmethod
            def get_supported_compute_types(_device: str, _device_index: int):
                return {"float32", "int8_float32"}

        with mock.patch.dict(sys.modules, {"ctranslate2": FakeCTranslate2()}):
            probe = _probe_cuda_runtime(0)

        self.assertTrue(probe.available)
        self.assertEqual("int8_float32", probe.compute_type)

    def test_nvidia_smi_timeout_does_not_block_device_discovery(self) -> None:
        import pretty_listener.transcription as transcription

        with mock.patch(
            "pretty_listener.transcription.subprocess.run",
            side_effect=subprocess.TimeoutExpired("nvidia-smi", 5),
        ):
            self.assertEqual([], transcription._query_cuda_devices())

    def test_each_cuda_choice_requires_its_own_successful_runtime_probe(self) -> None:
        def probe(device_index: int = 0) -> CudaRuntimeProbe:
            if device_index == 0:
                return CudaRuntimeProbe(2, compute_type="float16")
            return CudaRuntimeProbe(
                2,
                error="CTranslate2 CUDA device 1 failed: compute capability mismatch",
            )

        with (
            mock.patch(
                "pretty_listener.transcription._probe_cuda_runtime",
                side_effect=probe,
            ),
            mock.patch(
                "pretty_listener.transcription._query_cuda_devices",
                return_value=[
                    CudaDeviceInfo(0, "GPU 0", 12_288, physical_index=0),
                    CudaDeviceInfo(1, "GPU 1", 12_288, physical_index=1),
                ],
            ),
            mock.patch(
                "pretty_listener.transcription._unsupported_gpu_lines",
                return_value=[],
            ),
        ):
            cuda_choices = [
                choice
                for choice in list_whisper_devices()
                if choice.device_mode == "cuda"
            ]

        self.assertTrue(cuda_choices[0].enabled)
        self.assertFalse(cuda_choices[1].enabled)
        self.assertIn("compute capability mismatch", cuda_choices[1].reason)

    def test_cuda_visible_devices_are_exposed_as_logical_indices(self) -> None:
        physical_devices = [
            CudaDeviceInfo(
                0, "Physical GPU 0", 8_192, uuid="GPU-zero", physical_index=0
            ),
            CudaDeviceInfo(
                2, "Physical GPU 2", 24_576, uuid="GPU-two", physical_index=2
            ),
        ]
        with (
            mock.patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": "2,0"}),
            mock.patch(
                "pretty_listener.transcription._probe_cuda_runtime",
                return_value=CudaRuntimeProbe(2, compute_type="float16"),
            ),
            mock.patch(
                "pretty_listener.transcription._query_cuda_devices",
                return_value=physical_devices,
            ),
            mock.patch(
                "pretty_listener.transcription._query_cuda_logical_uuids",
                return_value=["GPU-two", "GPU-zero"],
            ),
            mock.patch(
                "pretty_listener.transcription._unsupported_gpu_lines",
                return_value=[],
            ),
        ):
            devices = [
                item for item in list_whisper_devices() if item.device_mode == "cuda"
            ]
            runtime = resolve_whisper_runtime("large", "cuda", 0)

        self.assertEqual(["cuda:0", "cuda:1"], [item.id for item in devices])
        self.assertEqual([0, 1], [item.device_index for item in devices])
        self.assertEqual([2, 0], [item.physical_index for item in devices])
        self.assertIn("Physical GPU 2", devices[0].label)
        self.assertIn("physical NVIDIA GPU 2", devices[0].reason)
        self.assertIn("Physical GPU 0", devices[1].label)
        self.assertEqual("cuda", runtime.device)
        self.assertEqual(0, runtime.device_index)
        self.assertIn("Physical GPU 2", runtime.label)

    def test_unmasked_multi_gpu_inventory_matches_cuda_uuid_order(self) -> None:
        physical_devices = [
            CudaDeviceInfo(
                0,
                "Small physical GPU",
                8_192,
                uuid="GPU-small",
                physical_index=0,
            ),
            CudaDeviceInfo(
                1,
                "Large physical GPU",
                24_576,
                uuid="GPU-large",
                physical_index=1,
            ),
        ]
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch(
                "pretty_listener.transcription._probe_cuda_runtime",
                return_value=CudaRuntimeProbe(2, compute_type="float16"),
            ),
            mock.patch(
                "pretty_listener.transcription._query_cuda_devices",
                return_value=physical_devices,
            ),
            mock.patch(
                "pretty_listener.transcription._query_cuda_logical_uuids",
                return_value=["GPU-large", "GPU-small"],
            ),
        ):
            runtime = resolve_whisper_runtime("large", "auto")

        self.assertEqual("cuda", runtime.device)
        self.assertEqual(0, runtime.device_index)
        self.assertIn("Large physical GPU", runtime.label)

    def test_summary_nvidia_inventory_is_logical_even_when_stt_probe_is_broken(self) -> None:
        physical_devices = [
            CudaDeviceInfo(0, "GPU zero", 8_192, physical_index=0),
            CudaDeviceInfo(2, "GPU two", 24_576, physical_index=2),
        ]
        with (
            mock.patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": "2,0"}),
            mock.patch(
                "pretty_listener.transcription._query_cuda_devices",
                return_value=physical_devices,
            ),
            mock.patch(
                "pretty_listener.transcription._query_cuda_driver_inventory",
                return_value=[],
            ),
        ):
            choices = list_nvidia_devices()

        self.assertEqual([0, 1], [choice.device_index for choice in choices])
        self.assertEqual([None, None], [choice.physical_index for choice in choices])
        self.assertIn("CUDA GPU 0", choices[0].label)
        self.assertIn("CUDA GPU 1", choices[1].label)

    def test_summary_nvidia_inventory_works_without_nvidia_smi(self) -> None:
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch(
                "pretty_listener.transcription._query_cuda_devices",
                return_value=[],
            ),
            mock.patch(
                "pretty_listener.transcription._query_cuda_driver_inventory",
                return_value=["GPU-visible"],
            ),
            mock.patch(
                "pretty_listener.transcription._query_cuda_logical_uuids",
                return_value=["GPU-visible"],
            ),
        ):
            choices = list_nvidia_devices()

        self.assertEqual(["cuda:0"], [choice.id for choice in choices])
        self.assertTrue(choices[0].enabled)
        self.assertEqual(0, choices[0].device_index)

    def test_numeric_mask_uses_cuda_uuid_order_instead_of_nvidia_indices(self) -> None:
        physical_devices = [
            CudaDeviceInfo(
                0,
                "Small NVML GPU",
                8_192,
                uuid="GPU-small",
                physical_index=0,
            ),
            CudaDeviceInfo(
                1,
                "Large NVML GPU",
                24_576,
                uuid="GPU-large",
                physical_index=1,
            ),
        ]
        with (
            mock.patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": "0,1"}),
            mock.patch(
                "pretty_listener.transcription._probe_cuda_runtime",
                return_value=CudaRuntimeProbe(2, compute_type="float16"),
            ),
            mock.patch(
                "pretty_listener.transcription._query_cuda_devices",
                return_value=physical_devices,
            ),
            mock.patch(
                "pretty_listener.transcription._query_cuda_logical_uuids",
                return_value=["GPU-large", "GPU-small"],
            ),
        ):
            runtime = resolve_whisper_runtime("large", "auto")

        self.assertEqual("cuda", runtime.device)
        self.assertEqual(0, runtime.device_index)
        self.assertIn("Large NVML GPU", runtime.label)

    def test_forced_cuda_uses_quantized_compute_on_six_gb_gpu(self) -> None:
        probe = CudaRuntimeProbe(
            1,
            compute_type="float16",
            supported_compute_types=frozenset({"float16", "int8_float16"}),
        )
        with (
            mock.patch(
                "pretty_listener.transcription._probe_cuda_runtime",
                return_value=probe,
            ),
            mock.patch(
                "pretty_listener.transcription._query_cuda_devices",
                return_value=[
                    CudaDeviceInfo(
                        0,
                        "RTX 3060",
                        6_144,
                        physical_index=0,
                    )
                ],
            ),
        ):
            runtime = resolve_whisper_runtime("turbo", "cuda", 0)
            automatic = resolve_whisper_runtime("turbo", "auto")

        self.assertEqual("cuda", runtime.device)
        self.assertEqual("int8_float16", runtime.compute_type)
        self.assertIn("memory-saving", runtime.reason)
        self.assertEqual("cuda", automatic.device)
        self.assertEqual("int8_float16", automatic.compute_type)

    def test_cuda_model_load_failure_is_actionable_and_never_retries_cpu(self) -> None:
        import pretty_listener.transcription as transcription
        # patch.dict restores sys.modules: load dependencies beforehand so it
        # cannot remove NumPy/compat first imported by the code under test.
        import pretty_listener.faster_whisper_compat  # noqa: F401

        calls: list[tuple[str, str, str, int]] = []

        class FakeWhisperModel:
            def __init__(
                self,
                model_size: str,
                device: str,
                compute_type: str,
                device_index: int = 0,
            ) -> None:
                calls.append((model_size, device, compute_type, device_index))
                if device == "cuda":
                    raise RuntimeError("cuda unavailable")
                self.device = device

        old_model = transcription._MODEL
        old_key = transcription._MODEL_KEY
        transcription._MODEL = None
        transcription._MODEL_KEY = None
        fake_module = types.SimpleNamespace(WhisperModel=FakeWhisperModel)
        try:
            with mock.patch.dict(sys.modules, {"faster_whisper": fake_module}):
                with self.assertRaisesRegex(
                    RuntimeError,
                    r"Could not load faster-whisper on CUDA device 0.*"
                    r"cuda unavailable.*CUDA/cuBLAS.*select CPU",
                ):
                    _load_model("small", "cuda", "float16", 0)
        finally:
            transcription._MODEL = old_model
            transcription._MODEL_KEY = old_key

        self.assertEqual([("small", "cuda", "float16", 0)], calls)

    def test_successful_model_load_wraps_real_whisper_decoder(self) -> None:
        from pretty_listener import faster_whisper_compat, transcription

        class FakeWhisperModel:
            def __init__(self, *_args, **_kwargs) -> None:  # type: ignore[no-untyped-def]
                self.marker = "delegate"

            def transcribe(self, audio, **_kwargs):  # type: ignore[no-untyped-def]
                return audio

        old_model = transcription._MODEL
        old_key = transcription._MODEL_KEY
        transcription._MODEL = None
        transcription._MODEL_KEY = None
        fake_module = types.SimpleNamespace(WhisperModel=FakeWhisperModel)
        try:
            with mock.patch.dict(sys.modules, {"faster_whisper": fake_module}):
                model = _load_model("small", "cpu", "int8", 0)
        finally:
            transcription._MODEL = old_model
            transcription._MODEL_KEY = old_key

        self.assertIsInstance(
            model,
            faster_whisper_compat.BundledFfmpegWhisperModel,
        )
        self.assertEqual("delegate", model.marker)

    def test_preload_model_job_reports_loaded_runtime(self) -> None:
        import pretty_listener.transcription as transcription

        old_key = transcription._MODEL_KEY
        transcription._MODEL_KEY = None

        def fake_load(
            model_size: str,
            device: str,
            compute_type: str,
            device_index: int = 0,
        ):
            transcription._MODEL_KEY = (model_size, device, compute_type, device_index)
            return object()

        try:
            with mock.patch("pretty_listener.transcription._load_model", fake_load):
                runtime = preload_model_job("small", "cuda", "float16", 1)
        finally:
            transcription._MODEL_KEY = old_key

        self.assertEqual("cuda", runtime.device)
        self.assertEqual("float16", runtime.compute_type)
        self.assertEqual(1, runtime.device_index)
        self.assertEqual("model preloaded on CUDA", runtime.reason)

    def test_preload_uses_supplied_local_path_without_downloading(self) -> None:
        events: queue.Queue = queue.Queue()
        with (
            mock.patch("pretty_listener.transcription._MODEL_KEY", None),
            mock.patch("pretty_listener.transcription._download_model_with_progress") as download,
            mock.patch("pretty_listener.transcription._load_model") as load,
        ):
            preload_model_job(
                "small",
                "cpu",
                "int8",
                event_queue=events,
                model_path="/models/whisper-small",
            )

        download.assert_not_called()
        load.assert_called_once_with(
            "small",
            "cpu",
            "int8",
            0,
            model_path="/models/whisper-small",
        )

    def test_whisper_download_request_uses_shared_fast_downloader(self) -> None:
        with mock.patch("pretty_listener.transcription.data_dir", return_value=Path("/data")):
            request_value = whisper_model_download_request(
                "small",
                route_policy="proxy",
                download_profile="stable",
                job_id="job",
                repo_id="Systran/faster-whisper-small",
                token="secret",
            )

        self.assertEqual("proxy", request_value.route_policy)
        self.assertEqual("stable", request_value.profile)
        self.assertEqual("model.bin", request_value.probe_filename)
        self.assertIn("model.bin", request_value.required_files)
        self.assertNotIn("secret", repr(request_value.destination))

    def test_multiple_turns_use_parallel_transcription_and_stream_in_order(self) -> None:
        event_queue: queue.Queue[object] = queue.Queue()
        turns = [
            SpeakerTurn(
                source="remote",
                started_at=10.0 + index,
                ended_at=10.8 + index,
                sample_rate=16_000,
                pcm_bytes=b"\x00\x00" * 16_000,
                device_name="monitor",
                speaker_voiceprint=[1.0, 0.0],
                local_cluster_id=1,
            )
            for index in range(3)
        ]
        fake_results = [
            (
                1,
                TranscriptionResult(
                    source="remote",
                    started_at=10.0,
                    ended_at=10.8,
                    recognized_at=20.0,
                    language="ru",
                    language_probability=0.9,
                    text="first",
                    device_name="monitor",
                ),
            ),
            (
                2,
                TranscriptionResult(
                    source="remote",
                    started_at=11.0,
                    ended_at=11.8,
                    recognized_at=21.0,
                    language="ru",
                    language_probability=0.9,
                    text="second",
                    device_name="monitor",
                ),
            ),
            (
                3,
                TranscriptionResult(
                    source="remote",
                    started_at=12.0,
                    ended_at=12.8,
                    recognized_at=22.0,
                    language="ru",
                    language_probability=0.9,
                    text="third",
                    device_name="monitor",
                ),
            ),
        ]

        with mock.patch(
            "pretty_listener.transcription._parallel_transcribe_turns",
            return_value=fake_results,
        ) as parallel:
            results = _transcribe_turns(
                turns,
                model=None,
                model_size="small",
                device="cpu",
                compute_type="int8",
                event_queue=event_queue,
                job_id="job-1",
                dialog_id=7,
            )

        turn_events: list[TranscribedTurnResult] = []
        while not event_queue.empty():
            event = event_queue.get_nowait()
            if isinstance(event, TranscribedTurnResult):
                turn_events.append(event)

        parallel.assert_called_once()
        self.assertEqual(["first", "second", "third"], [result.text for result in results])
        self.assertEqual([1, 2, 3], [event.turn_index for event in turn_events])
        self.assertEqual(["first", "second", "third"], [event.result.text for event in turn_events])

class FakeSegment:
    text = " live text "


class FakeInfo:
    language = "en"
    language_probability = 0.9


class FakeModel:
    def transcribe(self, path: str, language=None, vad_filter=True):  # type: ignore[no-untyped-def]
        return [FakeSegment()], FakeInfo()


if __name__ == "__main__":
    unittest.main()
