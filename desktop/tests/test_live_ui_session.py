from __future__ import annotations

import concurrent.futures
import importlib.util
import os
import random
import struct
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from pretty_listener.audio import CaptureDevice, CaptureDeviceSelection
from pretty_listener.live_session import (
    BoundedLiveBatchScheduler,
    LiveBatchEnvelope,
    LiveEchoGuard,
    LiveSession,
    LiveSessionState,
)
from pretty_listener.models import (
    AudioBatch,
    ProcessingProgress,
    SpeakerTurn,
    TranscribedTurnResult,
    TranscriptionResult,
)


def _batch(
    source: str,
    *,
    device_name: str,
    started_at: float,
    samples: list[int] | None = None,
    sample_rate: int = 16_000,
) -> AudioBatch:
    values = samples if samples is not None else [2_000] * sample_rate
    return AudioBatch(
        source=source,  # type: ignore[arg-type]
        device_name=device_name,
        started_at=started_at,
        ended_at=started_at + (len(values) / sample_rate),
        sample_rate=sample_rate,
        pcm_bytes=struct.pack(f"<{len(values)}h", *values),
    )


def _envelope(
    sequence: int,
    batch: AudioBatch,
    session_id: str = "session",
) -> LiveBatchEnvelope:
    return LiveBatchEnvelope(
        session_id=session_id,
        sequence=sequence,
        batch=batch,
        captured_at=float(sequence),
    )


class TailAudioBackend:
    def __init__(self, tail: AudioBatch) -> None:
        self.tail = tail
        self.on_batch = None
        self.selection = None
        self.tail_emitted = False

    def start(self, **kwargs) -> None:  # type: ignore[no-untyped-def]
        self.on_batch = kwargs["on_batch"]
        self.selection = kwargs.get("device_selection")

    def stop(self) -> None:
        if self.on_batch is not None and not self.tail_emitted:
            self.tail_emitted = True
            self.on_batch(self.tail)


class RaisingStopAudioBackend(TailAudioBackend):
    def __init__(self, tail: AudioBatch) -> None:
        super().__init__(tail)
        self.stop_calls = 0

    def stop(self) -> None:
        self.stop_calls += 1
        if self.stop_calls == 1:
            raise RuntimeError("capture teardown failed")


class FailingStartAudioBackend(TailAudioBackend):
    def __init__(self, tail: AudioBatch) -> None:
        super().__init__(tail)
        self.stop_calls = 0

    def start(self, **kwargs) -> None:  # type: ignore[no-untyped-def]
        super().start(**kwargs)
        raise RuntimeError("capture startup failed after opening a device")

    def stop(self) -> None:
        self.stop_calls += 1


class AlwaysFailingStopAudioBackend(TailAudioBackend):
    def stop(self) -> None:
        raise RuntimeError("permanent stop failure")


class MissingRemoteAudioBackend(TailAudioBackend):
    def __init__(self, tail: AudioBatch) -> None:
        super().__init__(tail)
        self.start_calls = 0

    def list_capture_devices(self) -> list[CaptureDevice]:
        return [CaptureDevice("mic", "self", is_default=True)]

    def start(self, **kwargs) -> None:  # type: ignore[no-untyped-def]
        self.start_calls += 1
        super().start(**kwargs)


class ControlledTranscription:
    def __init__(self) -> None:
        self.future: concurrent.futures.Future[TranscriptionResult] = (
            concurrent.futures.Future()
        )
        self.submitted: list[AudioBatch] = []

    def start(self) -> None:
        return

    def submit(self, batch: AudioBatch, **kwargs):  # type: ignore[no-untyped-def]
        self.submitted.append(batch)
        return self.future

    def drain_events(self) -> list[object]:
        return []

    def stop(self, wait: bool = False) -> None:
        return


class QueuedTranscription(ControlledTranscription):
    def __init__(self) -> None:
        super().__init__()
        self.futures: list[concurrent.futures.Future[TranscriptionResult]] = []

    def submit(self, batch: AudioBatch, **kwargs):  # type: ignore[no-untyped-def]
        self.submitted.append(batch)
        future: concurrent.futures.Future[TranscriptionResult] = concurrent.futures.Future()
        self.futures.append(future)
        return future


def _process_until(app, predicate, *, timeout: float = 2.0) -> None:  # type: ignore[no-untyped-def]
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    app.processEvents()
    if not predicate():
        raise AssertionError("Qt condition was not reached before timeout")


@unittest.skipIf(importlib.util.find_spec("PySide6") is None, "PySide6 is not installed")
class LiveUiSessionIntegrationTest(unittest.TestCase):
    @staticmethod
    def _main_window_class():  # type: ignore[no-untyped-def]
        from pretty_listener.ui import MainWindow

        return MainWindow

    def test_tail_emitted_during_backend_stop_is_saved_before_idle(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.storage import TranscriptRepository

        app = QApplication.instance() or QApplication([])
        tail = _batch(
            "self",
            device_name="mic-primary",
            started_at=10.0,
        )
        backend = TailAudioBackend(tail)
        transcription = ControlledTranscription()
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "live-tail.sqlite3")
                dialog_id = repository.create_dialog("Tail").id
                window = self._main_window_class()(
                    repository=repository,
                    audio_backend=backend,
                )
                window.transcription = transcription
                try:
                    window._load_dialogs(
                        select_dialog_id=dialog_id,
                        load_chat=True,
                    )
                    window._start_listening_after_model()

                    self.assertIsInstance(backend.selection, CaptureDeviceSelection)
                    window.stop_listening()

                    _process_until(
                        app,
                        lambda: bool(transcription.submitted),
                    )

                    self.assertEqual([tail], transcription.submitted)
                    self.assertTrue(window._live_stopping)
                    self.assertEqual(
                        LiveSessionState.DRAINING,
                        window._live_session.state,
                    )
                    self.assertEqual([], repository.list_utterances(dialog_id))

                    transcription.future.set_result(
                        TranscriptionResult(
                            source="self",
                            device_name="mic-primary",
                            started_at=tail.started_at,
                            ended_at=tail.ended_at,
                            recognized_at=12.0,
                            language="ru",
                            language_probability=1.0,
                            text="последняя реплика",
                        )
                    )
                    app.processEvents()

                    saved = repository.list_utterances(dialog_id)
                    self.assertEqual(
                        ["последняя реплика"],
                        [item.text for item in saved],
                    )
                    self.assertEqual("self", saved[0].source)
                    self.assertEqual(LiveSessionState.IDLE, window._live_session.state)
                    self.assertFalse(window._live_stopping)
                finally:
                    window.close()

    def test_backend_stop_error_does_not_strand_live_session(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.storage import TranscriptRepository

        app = QApplication.instance() or QApplication([])
        tail = _batch("self", device_name="mic-primary", started_at=10.0)
        backend = RaisingStopAudioBackend(tail)
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "live-stop.sqlite3")
                dialog_id = repository.create_dialog("Stop failure").id
                window = self._main_window_class()(
                    repository=repository,
                    audio_backend=backend,
                )
                window.transcription = ControlledTranscription()
                try:
                    window._load_dialogs(
                        select_dialog_id=dialog_id,
                        load_chat=True,
                    )
                    window._start_listening_after_model()

                    window.stop_listening()

                    _process_until(
                        app,
                        lambda: window._live_session.state is LiveSessionState.IDLE,
                    )

                    self.assertEqual(1, backend.stop_calls)
                    self.assertEqual(LiveSessionState.IDLE, window._live_session.state)
                    self.assertFalse(window._live_stopping)
                    self.assertFalse(window._listening)
                finally:
                    window.close()

    def test_partial_backend_start_failure_is_stopped_and_returns_idle(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.storage import TranscriptRepository

        app = QApplication.instance() or QApplication([])
        batch = _batch("self", device_name="mic-primary", started_at=10.0)
        backend = FailingStartAudioBackend(batch)
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "start-fail.sqlite3")
                dialog_id = repository.create_dialog("Start failure").id
                window = self._main_window_class()(
                    repository=repository,
                    audio_backend=backend,
                )
                window.transcription = ControlledTranscription()
                try:
                    window._load_dialogs(select_dialog_id=dialog_id, load_chat=True)
                    with mock.patch.object(window, "_show_critical"):
                        window._start_listening_after_model()
                    _process_until(
                        app,
                        lambda: window._live_session.state is LiveSessionState.IDLE,
                    )

                    self.assertEqual(1, backend.stop_calls)
                    self.assertFalse(window._listening)
                    self.assertFalse(window._live_stopping)
                    self.assertIsNone(window._live_scheduler)
                finally:
                    window.close()

    def test_live_preflight_requires_both_microphone_and_loopback(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.storage import TranscriptRepository

        app = QApplication.instance() or QApplication([])
        batch = _batch("self", device_name="mic", started_at=10.0)
        backend = MissingRemoteAudioBackend(batch)
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "routes.sqlite3")
                dialog_id = repository.create_dialog("Routes").id
                window = self._main_window_class()(
                    repository=repository,
                    audio_backend=backend,
                )
                window.transcription = ControlledTranscription()
                try:
                    window._load_dialogs(select_dialog_id=dialog_id, load_chat=True)
                    with mock.patch.object(window, "_show_critical") as critical:
                        window._start_listening_after_model()

                    critical.assert_called_once()
                    self.assertIn("систем", critical.call_args.args[0].casefold())
                    self.assertEqual(0, backend.start_calls)
                    self.assertEqual(LiveSessionState.IDLE, window._live_session.state)
                    self.assertFalse(window._listening)
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_stale_old_envelope_is_ignored_after_new_session(self) -> None:
        main_window = self._main_window_class()
        session = LiveSession()
        old_id = session.start("old")
        old_envelope = session.push(
            old_id,
            _batch("self", device_name="mic", started_at=1.0),
        )
        self.assertIsNotNone(old_envelope)
        session.abort(old_id)
        session.start("new")
        fake_window = SimpleNamespace(
            _live_session=session,
            _drain_live_ingress=mock.Mock(),
        )

        main_window._on_batch_ready(fake_window, old_envelope)

        fake_window._drain_live_ingress.assert_not_called()

    def test_terminal_failure_advances_bounded_device_fifo(self) -> None:
        main_window = self._main_window_class()
        scheduler = BoundedLiveBatchScheduler("session", max_pending_per_device=2)
        items = [
            _envelope(
                index,
                _batch("self", device_name="mic", started_at=float(index)),
            )
            for index in range(1, 5)
        ]
        reasons = [scheduler.offer(item).reason for item in items]
        fake_window = SimpleNamespace(
            _live_scheduler=scheduler,
            _live_final_latency_seconds=[],
            _submit_live_batch=mock.Mock(),
            _maybe_finish_live_drain=mock.Mock(),
        )

        # Completion is shared by success and terminal-failure paths.
        main_window._complete_live_envelope(fake_window, envelope=items[0])
        main_window._complete_live_envelope(fake_window, envelope=items[1])

        self.assertEqual(
            ["dispatched", "queued", "queued", "queue_full"],
            reasons,
        )
        self.assertEqual(2, scheduler.stats.peak_pending_for_device)
        self.assertEqual(1, scheduler.stats.overflow)
        self.assertEqual(
            [items[1], items[2]],
            [call.args[1] for call in fake_window._submit_live_batch.call_args_list],
        )

    def test_live_processing_failure_finishes_even_if_failure_ui_raises(self) -> None:
        main_window = self._main_window_class()
        fake_window = SimpleNamespace(
            _discarded_live_job_ids=set(),
            _live_envelopes_by_job={"live-error": object()},
            _mark_job_failed=mock.Mock(side_effect=RuntimeError("progress UI failed")),
            _finish_processing_job=mock.Mock(),
        )

        main_window._on_processing_failed(
            fake_window,
            ("live-error", "worker failed"),
        )

        fake_window._mark_job_failed.assert_called_once_with(
            "live-error",
            "worker failed",
        )
        fake_window._finish_processing_job.assert_called_once_with("live-error")

    def test_echo_leak_is_dropped_but_independent_overlap_is_submitted(self) -> None:
        main_window = self._main_window_class()
        generator = random.Random(8)
        remote_samples = [generator.randint(-12_000, 12_000) for _ in range(24_000)]
        leak_samples = [round(value * 0.4) for value in remote_samples]
        independent = [generator.randint(-12_000, 12_000) for _ in range(24_000)]
        remote = _envelope(
            1,
            _batch(
                "remote",
                device_name="loopback",
                started_at=10.0,
                samples=remote_samples,
            ),
        )
        leaked_self = _envelope(
            1,
            _batch(
                "self",
                device_name="mic",
                started_at=10.12,
                samples=leak_samples,
            ),
        )
        real_self = _envelope(
            2,
            _batch(
                "self",
                device_name="mic",
                started_at=10.15,
                samples=independent,
            ),
        )
        fake_window = SimpleNamespace(
            _live_scheduler=BoundedLiveBatchScheduler("session"),
            _live_echo_guard=LiveEchoGuard(),
            _live_echo_suppressed=0,
            _live_queue_overflow=0,
            _submit_live_batch=mock.Mock(),
            _set_status=mock.Mock(),
        )

        main_window._schedule_live_envelope(fake_window, remote)
        main_window._schedule_live_envelope(fake_window, leaked_self)
        main_window._schedule_live_envelope(fake_window, real_self)

        self.assertEqual(1, fake_window._live_echo_suppressed)
        submitted = [call.args[0] for call in fake_window._submit_live_batch.call_args_list]
        self.assertEqual([remote.batch, real_self.batch], submitted)
        self.assertEqual(["remote", "self"], [item.source for item in submitted])

    def test_accumulated_overlapping_ingress_observes_remote_before_self(self) -> None:
        main_window = self._main_window_class()
        own = _envelope(
            1,
            _batch("self", device_name="mic", started_at=10.0),
        )
        overlapping_remote = _envelope(
            1,
            _batch("remote", device_name="loopback", started_at=10.2),
        )
        later_remote = _envelope(
            2,
            _batch("remote", device_name="loopback", started_at=12.5),
        )

        ordered = main_window._ordered_live_ingress(
            [own, later_remote, overlapping_remote]
        )

        self.assertEqual(
            [overlapping_remote, own, later_remote],
            ordered,
        )

    def test_live_analysis_ui_error_completes_scheduler_envelope(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.storage import TranscriptRepository

        app = QApplication.instance() or QApplication([])
        remote = _batch("remote", device_name="loopback", started_at=10.0)
        envelope = _envelope(1, remote)
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "analysis-error.sqlite3")
                dialog_id = repository.create_dialog("Analysis error").id
                window = self._main_window_class()(
                    repository=repository,
                    audio_backend=TailAudioBackend(remote),
                )
                try:
                    scheduler = BoundedLiveBatchScheduler("session")
                    scheduler.offer(envelope)
                    window._live_scheduler = scheduler
                    window._live_envelopes_by_job["live-error"] = envelope
                    window._live_batches_by_job["live-error"] = remote
                    window._job_dialog_ids["live-error"] = dialog_id
                    turn = SpeakerTurn(
                        source="remote",
                        started_at=remote.started_at,
                        ended_at=remote.ended_at,
                        sample_rate=remote.sample_rate,
                        pcm_bytes=remote.pcm_bytes,
                    )
                    with (
                        mock.patch.object(
                            window,
                            "_coalesce_speaker_turns",
                            side_effect=RuntimeError("speaker DB unavailable"),
                        ),
                        mock.patch.object(window, "_show_warning"),
                    ):
                        window._on_live_analysis_ready(
                            ([turn], dialog_id, "live-error")
                        )

                    self.assertTrue(scheduler.is_idle)
                    self.assertNotIn("live-error", window._live_envelopes_by_job)
                    self.assertNotIn("live-error", window._live_batches_by_job)
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_live_analysis_event_drain_error_uses_terminal_failure_path(self) -> None:
        main_window = self._main_window_class()
        fake_window = SimpleNamespace(
            _discarded_live_job_ids=set(),
            _live_batches_by_job={"live-error": object()},
            _drain_processing_events=mock.Mock(
                side_effect=RuntimeError("event DB unavailable")
            ),
            _coalesce_speaker_turns=mock.Mock(),
            _fail_live_job=mock.Mock(),
        )

        main_window._on_live_analysis_ready(
            fake_window,
            ([], 3, "live-error"),
        )

        fake_window._fail_live_job.assert_called_once_with(
            "live-error",
            "event DB unavailable",
        )
        fake_window._coalesce_speaker_turns.assert_not_called()

    def test_live_second_insert_failure_rolls_back_batch_and_is_terminal(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.storage import TranscriptRepository

        app = QApplication.instance() or QApplication([])
        remote = _batch("remote", device_name="loopback", started_at=20.0)
        envelope = _envelope(1, remote)
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "save-error.sqlite3")
                dialog_id = repository.create_dialog("Save error").id
                window = self._main_window_class()(
                    repository=repository,
                    audio_backend=TailAudioBackend(remote),
                )
                try:
                    scheduler = BoundedLiveBatchScheduler("session")
                    scheduler.offer(envelope)
                    window._live_scheduler = scheduler
                    window._live_envelopes_by_job["live-save-error"] = envelope
                    window._live_batches_by_job["live-save-error"] = remote
                    window._job_dialog_ids["live-save-error"] = dialog_id
                    results = [
                        TranscriptionResult(
                            source="remote",
                            started_at=20.0 + index,
                            ended_at=20.5 + index,
                            recognized_at=23.0,
                            language="ru",
                            language_probability=1.0,
                            text=f"result {index}",
                        )
                        for index in range(2)
                    ]
                    original_insert = repository._insert_result_locked
                    insert_calls = 0

                    def fail_second_insert(*args, **kwargs):  # type: ignore[no-untyped-def]
                        nonlocal insert_calls
                        insert_calls += 1
                        if insert_calls == 2:
                            raise RuntimeError("database is read-only")
                        return original_insert(*args, **kwargs)

                    with (
                        mock.patch.object(
                            repository,
                            "_insert_result_locked",
                            side_effect=fail_second_insert,
                        ),
                        mock.patch.object(window, "_show_warning"),
                        mock.patch.object(window, "_finalize_dialog_speakers") as finalize,
                    ):
                        window._on_live_attributed_ready(
                            ("live-save-error", results, None)
                        )

                    self.assertEqual(2, insert_calls)
                    self.assertEqual([], repository.list_utterances(dialog_id))
                    finalize.assert_not_called()
                    self.assertTrue(scheduler.is_idle)
                    self.assertNotIn("live-save-error", window._live_envelopes_by_job)
                    self.assertIn("error", window.status_label.text().casefold())
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_live_speaker_repair_failure_rolls_back_insert_transaction(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.storage import TranscriptRepository

        app = QApplication.instance() or QApplication([])
        remote = _batch("remote", device_name="loopback", started_at=22.0)
        envelope = _envelope(1, remote)
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "repair-error.sqlite3")
                dialog_id = repository.create_dialog("Repair error").id
                window = self._main_window_class()(
                    repository=repository,
                    audio_backend=TailAudioBackend(remote),
                )
                try:
                    scheduler = BoundedLiveBatchScheduler("session")
                    scheduler.offer(envelope)
                    window._live_scheduler = scheduler
                    window._live_envelopes_by_job["live-repair-error"] = envelope
                    window._live_batches_by_job["live-repair-error"] = remote
                    window._job_dialog_ids["live-repair-error"] = dialog_id
                    result = TranscriptionResult(
                        source="remote",
                        started_at=22.0,
                        ended_at=22.5,
                        recognized_at=24.0,
                        language="ru",
                        language_probability=1.0,
                        text="atomic repair",
                    )

                    with (
                        mock.patch.object(
                            repository,
                            "_repair_speaker_duplicates_locked",
                            side_effect=RuntimeError("repair failed"),
                        ) as repair,
                        mock.patch.object(window, "_show_warning"),
                    ):
                        window._on_live_attributed_ready(
                            ("live-repair-error", [result], None)
                        )

                    repair.assert_called_once()
                    self.assertEqual([], repository.list_utterances(dialog_id))
                    self.assertTrue(scheduler.is_idle)
                    self.assertNotIn(
                        "live-repair-error",
                        window._live_envelopes_by_job,
                    )
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_late_progress_after_terminal_job_is_ignored(self) -> None:
        main_window = self._main_window_class()
        progress = ProcessingProgress(
            job_id="finished-live",
            kind="live_batch",
            stage="transcribing",
            completed_units=1,
            total_units=2,
            percent=50,
            label="late",
            detail="must be ignored",
            updated_at=1.0,
        )
        fake_window = SimpleNamespace(
            _closing=False,
            _discarded_live_job_ids=set(),
            _terminal_processing_job_ids={"finished-live"},
            _processing_jobs={},
            _update_media_import_progress_from_event=mock.Mock(),
        )

        main_window._handle_processing_event(fake_window, progress)

        self.assertEqual({}, fake_window._processing_jobs)

    def test_close_waits_for_live_result_even_when_capture_stop_reports_error(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.storage import TranscriptRepository

        app = QApplication.instance() or QApplication([])
        own = _batch("self", device_name="mic", started_at=30.0)
        backend = AlwaysFailingStopAudioBackend(own)
        transcription = ControlledTranscription()
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "close.sqlite3")
                dialog_id = repository.create_dialog("Close").id
                window = self._main_window_class()(
                    repository=repository,
                    audio_backend=backend,
                )
                window.transcription = transcription
                window._load_dialogs(select_dialog_id=dialog_id, load_chat=True)
                window._start_listening_after_model()
                session_id = window._live_session.session_id
                self.assertIsNotNone(session_id)
                envelope = window._live_session.push(session_id or "", own)
                self.assertIsNotNone(envelope)
                window._on_batch_ready(envelope)
                self.assertEqual([own], transcription.submitted)

                with (
                    mock.patch.object(repository, "close", wraps=repository.close) as close,
                    mock.patch.object(window, "_show_warning") as warning,
                ):
                    window.close()
                    _process_until(
                        app,
                        lambda: window._live_session.state is LiveSessionState.DRAINING,
                    )
                    close.assert_not_called()
                    transcription.future.set_result(
                        TranscriptionResult(
                            source="self",
                            device_name="mic",
                            started_at=30.0,
                            ended_at=31.0,
                            recognized_at=32.0,
                            language="ru",
                            language_probability=1.0,
                            text="saved before close",
                        )
                    )
                    _process_until(app, lambda: window._closing)
                    close.assert_called_once()
                    warning.assert_not_called()
                with TranscriptRepository(Path(temp_dir) / "close.sqlite3") as reopened:
                    self.assertEqual(
                        ["saved before close"],
                        [row.text for row in reopened.list_utterances(dialog_id)],
                    )

    def test_close_drains_full_live_queue_and_stop_tail_without_blocking_qt(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication

        from pretty_listener.storage import TranscriptRepository

        app = QApplication.instance() or QApplication([])
        batches = [
            _batch("self", device_name="mic", started_at=30.0 + index)
            for index in range(4)
        ]
        backend = TailAudioBackend(batches[-1])
        transcription = QueuedTranscription()
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                path = Path(temp_dir) / "close-tail.sqlite3"
                repository = TranscriptRepository(path)
                dialog_id = repository.create_dialog("Close tail").id
                window = self._main_window_class()(
                    repository=repository,
                    audio_backend=backend,
                )
                window.transcription = transcription
                try:
                    window._load_dialogs(select_dialog_id=dialog_id, load_chat=True)
                    window._start_listening_after_model()
                    for batch in batches[:-1]:
                        backend.on_batch(batch)
                    app.processEvents()
                    self.assertEqual(2, window._live_scheduler.pending_count)

                    with mock.patch.object(
                        repository, "close", wraps=repository.close
                    ) as close:
                        self.assertFalse(window.close())
                        # A repeated window close must neither abort nor restart
                        # the existing stop/drain operation.
                        self.assertFalse(window.close())
                        tick = mock.Mock()
                        QTimer.singleShot(0, tick)
                        _process_until(
                            app,
                            lambda: window._live_session.state is LiveSessionState.DRAINING,
                        )
                        tick.assert_called_once()
                        close.assert_not_called()
                        self.assertEqual(3, window._live_scheduler.pending_count)
                        self.assertEqual(0, window._live_queue_overflow)
                        # Even a slow final decoder must not make close discard
                        # the remaining queue when the watchdog fires.
                        window._on_live_drain_timeout()
                        self.assertEqual(3, window._live_scheduler.pending_count)
                        self.assertFalse(window._closing)

                        for index, batch in enumerate(batches):
                            _process_until(app, lambda: len(transcription.futures) > index)
                            transcription.futures[index].set_result(
                                TranscriptionResult(
                                    source="self",
                                    device_name="mic",
                                    started_at=batch.started_at,
                                    ended_at=batch.ended_at,
                                    recognized_at=40.0 + index,
                                    language="ru",
                                    language_probability=1.0,
                                    text=f"saved {index}",
                                )
                            )
                            app.processEvents()
                        _process_until(app, lambda: window._closing)
                        close.assert_called_once()

                    self.assertEqual(batches, transcription.submitted)
                    with TranscriptRepository(path) as reopened:
                        self.assertEqual(
                            [f"saved {index}" for index in range(4)],
                            [row.text for row in reopened.list_utterances(dialog_id)],
                        )
                finally:
                    # Keep teardown deterministic if an assertion above fails.
                    window._live_session.abort()
                    window.close()

    def test_self_live_streamed_persistence_error_completes_scheduler_envelope(
        self,
    ) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.storage import TranscriptRepository

        app = QApplication.instance() or QApplication([])
        own = _batch("self", device_name="mic", started_at=25.0)
        envelope = _envelope(1, own)
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "self-error.sqlite3")
                dialog_id = repository.create_dialog("Self save error").id
                window = self._main_window_class()(
                    repository=repository,
                    audio_backend=TailAudioBackend(own),
                )
                try:
                    scheduler = BoundedLiveBatchScheduler("session")
                    scheduler.offer(envelope)
                    window._live_scheduler = scheduler
                    window._live_envelopes_by_job["self-save-error"] = envelope
                    window._job_dialog_ids["self-save-error"] = dialog_id
                    result = TranscriptionResult(
                        source="self",
                        device_name="mic",
                        started_at=25.0,
                        ended_at=25.5,
                        recognized_at=27.0,
                        language="ru",
                        language_probability=1.0,
                        text="self result",
                    )
                    event = TranscribedTurnResult(
                        job_id="self-save-error",
                        dialog_id=dialog_id,
                        result=result,
                        file_index=None,
                        turn_index=1,
                        total_turns=1,
                    )

                    with (
                        mock.patch.object(
                            repository,
                            "insert_assigned_result",
                            side_effect=RuntimeError("self DB unavailable"),
                        ),
                        mock.patch.object(
                            window.transcription,
                            "drain_events",
                            return_value=[event],
                        ),
                        mock.patch.object(window, "_show_warning"),
                    ):
                        window._on_transcription_ready(
                            (result, dialog_id, "self-save-error")
                        )

                    self.assertTrue(scheduler.is_idle)
                    self.assertNotIn("self-save-error", window._live_envelopes_by_job)
                    self.assertEqual([], repository.list_utterances(dialog_id))
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_live_drain_watchdog_force_stops_and_returns_session_to_idle(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.storage import TranscriptRepository

        app = QApplication.instance() or QApplication([])
        remote = _batch("remote", device_name="loopback", started_at=30.0)
        envelope = _envelope(1, remote)
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "watchdog.sqlite3")
                dialog_id = repository.create_dialog("Watchdog").id
                window = self._main_window_class()(
                    repository=repository,
                    audio_backend=TailAudioBackend(remote),
                )
                old_service = ControlledTranscription()
                new_service = ControlledTranscription()
                window.transcription = old_service
                try:
                    session_id = window._live_session.start("session")
                    window._live_session.begin_stop(session_id)
                    window._live_session.capture_stopped(session_id)
                    scheduler = BoundedLiveBatchScheduler(session_id)
                    scheduler.offer(envelope)
                    window._live_scheduler = scheduler
                    window._live_stopping = True
                    window._live_dialog_id = dialog_id
                    window._live_envelopes_by_job["live-timeout"] = envelope
                    window._live_batches_by_job["live-timeout"] = remote
                    window._job_dialog_ids["live-timeout"] = dialog_id

                    with (
                        mock.patch.object(window, "_stop_worker_service") as stop_service,
                        mock.patch.object(
                            window,
                            "_new_transcription_service",
                            return_value=new_service,
                        ) as new_transcription,
                        mock.patch.object(window, "_show_warning") as warning,
                    ):
                        window._on_live_drain_timeout()

                    stop_service.assert_called_once_with(old_service, force=True)
                    new_transcription.assert_called_once_with(
                        window.transcription_settings.live_model_size,
                        live_mode=True,
                    )
                    warning.assert_called_once()
                    self.assertIs(new_service, window.transcription)
                    self.assertEqual(LiveSessionState.IDLE, window._live_session.state)
                    self.assertFalse(window._live_stopping)
                    self.assertIsNone(window._live_scheduler)
                    self.assertNotIn("live-timeout", window._discarded_live_job_ids)
                    self.assertIn(
                        "live-timeout",
                        window._terminal_processing_job_ids,
                    )
                    self.assertIn("Live-очередь", window.status_label.text())
                finally:
                    window.close()
                    repository.close()
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
