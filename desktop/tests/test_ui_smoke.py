from __future__ import annotations

import importlib.util
import concurrent.futures
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


class FakeAudioBackend:
    def start(self, **kwargs):  # type: ignore[no-untyped-def]
        pass

    def stop(self) -> None:
        pass


@unittest.skipIf(importlib.util.find_spec("PySide6") is None, "PySide6 is not installed")
class UiSmokeTest(unittest.TestCase):
    def test_summary_cuda_choices_use_independent_logical_nvidia_inventory(
        self,
    ) -> None:
        from pretty_listener.runtime import BuildCapabilities
        from pretty_listener.transcription import WhisperDeviceChoice
        from pretty_listener.ui import MainWindow

        capabilities = BuildCapabilities(
            platform="linux",
            architecture="x86_64",
            audio_backend="PulseAudio",
            builtin_summary_accelerator="cuda",
            bundled_ffmpeg=True,
            bundled_ffprobe=True,
        )
        # The disabled CUDA row simulates a visible GPU with a broken CT2 STT
        # runtime. Summary uses llama.cpp and must use its own logical inventory.
        stt_choices = [
            WhisperDeviceChoice("auto", "Авто", device_mode="auto"),
            WhisperDeviceChoice("cpu", "CPU", device_mode="cpu"),
            WhisperDeviceChoice(
                "cuda:2",
                "physical diagnostic row",
                enabled=False,
                device_mode="cuda",
                device_index=2,
                physical_index=2,
            ),
        ]
        summary_devices = [
            WhisperDeviceChoice(
                "cuda:0",
                "CUDA 0: GPU two",
                device_mode="cuda",
                device_index=0,
                physical_index=2,
            ),
            WhisperDeviceChoice(
                "cuda:1",
                "CUDA 1: GPU zero",
                device_mode="cuda",
                device_index=1,
                physical_index=0,
            ),
        ]
        with (
            mock.patch(
                "pretty_listener.ui.build_capabilities",
                return_value=capabilities,
            ),
            mock.patch(
                "pretty_listener.ui.list_nvidia_devices",
                return_value=summary_devices,
            ) as inventory,
        ):
            choices = MainWindow._summary_device_choices(stt_choices)
            inventory.return_value = []
            choices_without_gpu = MainWindow._summary_device_choices(stt_choices)

        self.assertEqual(
            ["auto", "cpu", "cuda:0", "cuda:1"],
            [choice.id for choice in choices],
        )
        self.assertEqual([2, 0], [choice.physical_index for choice in choices[2:]])
        self.assertTrue(all(choice.enabled for choice in choices))
        self.assertEqual(["auto", "cpu"], [choice.id for choice in choices_without_gpu])

    def test_summary_prepare_hard_blocks_an_unsafe_memory_estimate(self) -> None:
        from pretty_listener.settings import SummarySettings
        from pretty_listener.summary import (
            DEFAULT_SUMMARY_MODEL,
            SUMMARY_BACKEND_BUILTIN_GGUF,
            summary_model_by_name,
        )
        from pretty_listener.ui import MainWindow

        warning = mock.Mock()
        submit = mock.Mock()
        window = SimpleNamespace(
            _is_busy=lambda: False,
            _active_dialog_summary=lambda: SimpleNamespace(id=1),
            repository=SimpleNamespace(list_utterances=lambda _dialog_id: [object()]),
            _summary_model_for_prepare=lambda: summary_model_by_name(
                DEFAULT_SUMMARY_MODEL
            ),
            _summary_worker_is_reusable=lambda _spec: False,
            _effective_summary_backend=lambda: SUMMARY_BACKEND_BUILTIN_GGUF,
            summary_settings=SummarySettings(model_name=DEFAULT_SUMMARY_MODEL),
            _whisper_runtime=SimpleNamespace(label="CPU"),
            _show_warning=warning,
            _confirm=lambda *_args: True,
            _summary_executor=SimpleNamespace(submit=submit),
        )

        with mock.patch(
            "pretty_listener.ui.estimate_summary_hardware",
            return_value=SimpleNamespace(
                blocked=True,
                warning="Недостаточно RAM",
            ),
        ):
            MainWindow._prepare_dialog_summary(window)

        warning.assert_called_once()
        self.assertIn("Недостаточно RAM", warning.call_args.args[0])
        submit.assert_not_called()

    def test_summary_job_captures_old_service_before_background_submit(self) -> None:
        from pretty_listener.settings import SummarySettings
        from pretty_listener.summary import (
            DEFAULT_SUMMARY_MODEL,
            SUMMARY_BACKEND_BUILTIN_GGUF,
            summary_model_by_name,
        )
        from pretty_listener.ui import MainWindow

        class CapturingExecutor:
            def __init__(self) -> None:
                self.callback = None

            def submit(self, callback):  # type: ignore[no-untyped-def]
                self.callback = callback
                return concurrent.futures.Future()

        old_service = mock.Mock()
        old_service.prepare_summary.return_value = "summary"
        executor = CapturingExecutor()
        progress = mock.Mock()
        window = SimpleNamespace(
            _is_busy=lambda: False,
            _active_dialog_summary=lambda: SimpleNamespace(id=1),
            repository=SimpleNamespace(list_utterances=lambda _dialog_id: [object()]),
            _summary_model_for_prepare=lambda: summary_model_by_name(
                DEFAULT_SUMMARY_MODEL
            ),
            _summary_worker_is_reusable=lambda _spec: True,
            _effective_summary_backend=lambda: SUMMARY_BACKEND_BUILTIN_GGUF,
            summary_settings=SummarySettings(model_name=DEFAULT_SUMMARY_MODEL),
            _whisper_runtime=SimpleNamespace(label="CPU"),
            _show_warning=mock.Mock(),
            _show_info=mock.Mock(),
            _confirm=lambda *_args: True,
            _summary_hf_download_needed=lambda _model: False,
            summary_progress=SimpleNamespace(
                setRange=mock.Mock(),
                setValue=mock.Mock(),
                setFormat=mock.Mock(),
            ),
            summary_text=SimpleNamespace(setPlainText=mock.Mock()),
            _set_status=mock.Mock(),
            _t=lambda text: text,
            _refresh_transport_state=mock.Mock(),
            _summary_generation_options=lambda: {"context_tokens": 8_192},
            summary_service=old_service,
            _summary_executor=executor,
            signals=SimpleNamespace(
                summary_progress=SimpleNamespace(emit=progress),
            ),
            _on_summary_future_done=mock.Mock(),
            _summary_created_at=None,
        )

        with mock.patch(
            "pretty_listener.ui.estimate_summary_hardware",
            side_effect=AssertionError("resident worker needs no startup preflight"),
        ):
            MainWindow._prepare_dialog_summary(window)
        window.summary_service = mock.Mock()
        self.assertIsNotNone(executor.callback)
        self.assertEqual("summary", executor.callback())

        old_service.begin_job.assert_called_once_with()
        old_service.prepare_summary.assert_called_once()
        window.summary_service.prepare_summary.assert_not_called()

    def test_stale_summary_model_download_cannot_finish_a_new_job(self) -> None:
        from pretty_listener.ui import MainWindow

        ready = mock.Mock()
        failed = mock.Mock()
        future: concurrent.futures.Future[str] = concurrent.futures.Future()
        future.set_result("old model")
        window = SimpleNamespace(
            _summary_model_loading=True,
            _summary_model_job_id="new-job",
            signals=SimpleNamespace(
                summary_model_ready=SimpleNamespace(emit=ready),
                summary_model_failed=SimpleNamespace(emit=failed),
            ),
        )

        MainWindow._on_summary_model_future_done(window, future, "old-job")

        ready.assert_not_called()
        failed.assert_not_called()

    def test_window_close_stops_separate_ollama_pull_service(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(
                    repository=repository,
                    audio_backend=FakeAudioBackend(),
                )
                pull_service = mock.Mock()
                window._summary_model_job_service = pull_service
                try:
                    window.close()
                    pull_service.close.assert_called_once_with()
                finally:
                    repository.close()
        app.processEvents()

    def test_window_close_ignores_late_cloud_ui_callbacks(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                dialog = repository.create_dialog("Late cloud callback")
                with mock.patch.object(
                    MainWindow,
                    "_restore_cloud_session",
                    return_value=None,
                ):
                    window = MainWindow(
                        repository=repository,
                        audio_backend=FakeAudioBackend(),
                    )
                confirm = mock.Mock(return_value=True)
                window._confirm = confirm  # type: ignore[method-assign]
                window._summary_job_id = "late-summary"
                window._summary_running = True
                with mock.patch.object(
                    repository,
                    "insert_dialog_summary",
                ) as insert_summary:
                    window.close()
                    window.signals.auth_completed.emit(
                        (
                            SimpleNamespace(
                                user=SimpleNamespace(subject="late-user"),
                                storage_warning=None,
                            ),
                            True,
                        )
                    )
                    window.signals.cloud_profile_failed.emit(
                        SimpleNamespace(status_code=401, message="late 401")
                    )
                    window.signals.summary_ready.emit(
                        (
                            "late-summary",
                            dialog.id,
                            "cloud",
                            "Cloud",
                            "must not be stored",
                            1,
                            time.time(),
                            time.time(),
                        )
                    )
                    app.processEvents()

                    confirm.assert_not_called()
                    insert_summary.assert_not_called()
                repository.close()
        app.processEvents()

    def test_community_turns_bypass_legacy_boundary_coalescing(self) -> None:
        from pretty_listener.models import SpeakerClusterPlan, SpeakerTurn
        from pretty_listener.ui import MainWindow

        repository = mock.Mock()
        repository.plan_speaker_clusters.return_value = SpeakerClusterPlan(
            assignments={1: None},
            provisional_cluster_ids=frozenset({1}),
        )
        window = SimpleNamespace(
            repository=repository,
            _job_speaker_assignments={},
            _job_provisional_speaker_clusters={},
            _job_dialog_ids={"job-1": 3},
        )
        turns = [
            SpeakerTurn(
                source="remote",
                started_at=10.0,
                ended_at=11.0,
                sample_rate=16_000,
                pcm_bytes=b"",
                local_cluster_id=1,
                diarization_backend="pyannote-community-1",
            ),
            SpeakerTurn(
                source="remote",
                started_at=11.0,
                ended_at=12.0,
                sample_rate=16_000,
                pcm_bytes=b"",
                local_cluster_id=1,
                diarization_backend="pyannote-community-1",
            ),
        ]

        result = MainWindow._coalesce_speaker_turns(
            window,  # type: ignore[arg-type]
            "job-1",
            turns,
            allow_short_neural_clusters=True,
        )

        self.assertEqual(
            [(10.0, 11.0), (11.0, 12.0)],
            [(turn.started_at, turn.ended_at) for turn in result],
        )
        self.assertEqual({1: None}, window._job_speaker_assignments["job-1"])
        self.assertEqual({1}, window._job_provisional_speaker_clusters["job-1"])
        repository.plan_speaker_clusters.assert_called_once()
        repository.score_voiceprints_against_speakers.assert_not_called()

    def test_main_window_uses_branded_application_icon(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(
                    repository=repository,
                    audio_backend=FakeAudioBackend(),
                )
                try:
                    app.processEvents()
                    self.assertFalse(window.windowIcon().isNull())
                finally:
                    window.close()

    def test_summary_backend_choices_show_ollama_only_when_available(self) -> None:
        from pretty_listener.summary import SUMMARY_BACKEND_OLLAMA
        from pretty_listener.ui import MainWindow

        with mock.patch("pretty_listener.ui.ollama_is_available", return_value=False):
            self.assertNotIn(
                SUMMARY_BACKEND_OLLAMA,
                [value for value, _ in MainWindow._summary_backend_choices()],
            )

        with mock.patch("pretty_listener.ui.ollama_is_available", return_value=True):
            self.assertIn(
                SUMMARY_BACKEND_OLLAMA,
                [value for value, _ in MainWindow._summary_backend_choices()],
            )

    def test_settings_dialog_opens_with_scroll_area(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QPoint, QTimer
        from PySide6.QtWidgets import (
            QApplication,
            QDialog,
            QDialogButtonBox,
            QLabel,
            QComboBox,
            QScrollArea,
            QSpinBox,
            QStyle,
            QStyleOptionComboBox,
            QTabWidget,
        )

        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.transcription import WhisperDeviceChoice
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(
                    repository=repository,
                    audio_backend=FakeAudioBackend(),
                )
                captured = {}

                def close_settings_dialog() -> None:
                    active = app.activeModalWidget()
                    if active is not None:
                        active.resize(active.minimumSize())
                        active.layout().activate()
                        app.processEvents()
                    captured["dialog"] = active
                    captured["scrolls"] = (
                        active.findChildren(QScrollArea) if active is not None else []
                    )
                    captured["buttons"] = (
                        active.findChildren(QDialogButtonBox) if active is not None else []
                    )
                    captured["tab_texts"] = [
                        [
                            tab.tabText(index)
                            for index in range(tab.count())
                        ]
                        for tab in (active.findChildren(QTabWidget) if active is not None else [])
                    ]
                    captured["download_route"] = (
                        active.findChild(QComboBox, "hfRouteCombo")
                        if active is not None
                        else None
                    )
                    captured["download_profile"] = (
                        active.findChild(QComboBox, "hfDownloadProfileCombo")
                        if active is not None
                        else None
                    )
                    captured["interface_theme"] = (
                        active.findChild(QComboBox, "interfaceThemeCombo")
                        if active is not None
                        else None
                    )
                    captured["interface_language"] = (
                        active.findChild(QComboBox, "interfaceLanguageCombo")
                        if active is not None
                        else None
                    )
                    captured["transcription_model"] = (
                        active.findChild(QComboBox, "transcriptionModelCombo")
                        if active is not None
                        else None
                    )
                    captured["live_transcription_model"] = (
                        active.findChild(QComboBox, "liveTranscriptionModelCombo")
                        if active is not None
                        else None
                    )
                    captured["stt_device"] = (
                        active.findChild(QComboBox, "sttDeviceCombo")
                        if active is not None
                        else None
                    )
                    captured["summary_device"] = (
                        active.findChild(QComboBox, "summaryDeviceCombo")
                        if active is not None
                        else None
                    )
                    captured["stt_workers"] = (
                        active.findChild(QSpinBox, "sttWorkersSpin")
                        if active is not None
                        else None
                    )
                    captured["diarization_backend"] = (
                        active.findChild(QComboBox, "diarizationBackendCombo")
                        if active is not None
                        else None
                    )
                    captured["summary_context"] = (
                        active.findChild(QLabel, "summaryContextValue")
                        if active is not None
                        else None
                    )
                    captured["summary_context_spin"] = (
                        active.findChild(QSpinBox, "summaryContextSpin")
                        if active is not None
                        else None
                    )
                    if active is not None and captured["scrolls"]:
                        scroll = captured["scrolls"][0]
                        viewport = scroll.viewport()
                        captured["settings_content_width"] = scroll.widget().width()
                        captured["settings_viewport_width"] = viewport.width()
                        captured["horizontal_scroll_maximum"] = (
                            scroll.horizontalScrollBar().maximum()
                        )
                        captured["visible_combo_bounds"] = []
                        for combo in active.findChildren(QComboBox):
                            if not combo.isVisible():
                                continue
                            left = combo.mapTo(viewport, QPoint(0, 0)).x()
                            option = QStyleOptionComboBox()
                            combo.initStyleOption(option)
                            arrow = combo.style().subControlRect(
                                QStyle.CC_ComboBox,
                                option,
                                QStyle.SC_ComboBoxArrow,
                                combo,
                            )
                            captured["visible_combo_bounds"].append(
                                (
                                    combo.objectName(),
                                    left,
                                    left + combo.width(),
                                    left + arrow.left(),
                                    left + arrow.right() + 1,
                                )
                            )
                    if active is not None:
                        active.reject()

                try:
                    long_device_label = (
                        "0000:01:00.0 Display controller: Example Corporation "
                        "Extremely Long Unsupported Graphics Adapter Name "
                        "With Diagnostic Suffix · не поддерживается"
                    )
                    device_choices = [
                        WhisperDeviceChoice(
                            id="auto",
                            label="Авто",
                            device_mode="auto",
                        ),
                        WhisperDeviceChoice(
                            id="cpu",
                            label="CPU",
                            device_mode="cpu",
                            reason="CPU/int8",
                        ),
                        WhisperDeviceChoice(
                            id="unsupported:geometry",
                            label=long_device_label,
                            enabled=False,
                            device_mode="unsupported",
                            reason="geometry regression fixture",
                        ),
                    ]
                    with mock.patch(
                        "pretty_listener.ui.list_whisper_devices",
                        return_value=device_choices,
                    ):
                        QTimer.singleShot(0, close_settings_dialog)
                        window._open_settings_dialog()

                    self.assertIsInstance(captured.get("dialog"), QDialog)
                    self.assertTrue(captured["scrolls"])
                    self.assertTrue(captured["buttons"])
                    self.assertIn(["Модели", "API"], captured["tab_texts"])
                    self.assertEqual("auto", captured["download_route"].currentData())
                    self.assertEqual("maximum", captured["download_profile"].currentData())
                    self.assertEqual("system", captured["interface_theme"].currentData())
                    self.assertEqual(
                        "system",
                        captured["interface_language"].currentData(),
                    )
                    self.assertEqual(
                        ["system", "ru", "en", "de", "fr", "it", "es", "pt"],
                        [
                            captured["interface_language"].itemData(index)
                            for index in range(captured["interface_language"].count())
                        ],
                    )
                    self.assertEqual(
                        ["system", "white", "blue", "black"],
                        [
                            captured["interface_theme"].itemData(index)
                            for index in range(captured["interface_theme"].count())
                        ],
                    )
                    self.assertEqual(
                        [
                            "tiny",
                            "base",
                            "small",
                            "medium",
                            "turbo",
                            "parakeet",
                            "large",
                        ],
                        [
                            captured["transcription_model"].itemData(index)
                            for index in range(
                                captured["transcription_model"].count()
                            )
                        ],
                    )
                    self.assertEqual(
                        "Parakeet TDT v3 Q8",
                        captured["transcription_model"].currentText(),
                    )
                    self.assertEqual(
                        "parakeet",
                        captured["transcription_model"].currentData(),
                    )
                    self.assertEqual(
                        ["tiny", "base", "small", "medium", "turbo", "large"],
                        [
                            captured["live_transcription_model"].itemData(index)
                            for index in range(
                                captured["live_transcription_model"].count()
                            )
                        ],
                    )
                    self.assertEqual(
                        "turbo",
                        captured["live_transcription_model"].currentData(),
                    )
                    self.assertEqual(
                        -1,
                        captured["live_transcription_model"].findData("parakeet"),
                    )
                    self.assertEqual("auto", captured["stt_device"].currentData())
                    self.assertEqual("auto", captured["summary_device"].currentData())
                    self.assertTrue(captured["stt_device"].isEnabled())
                    self.assertIn("live Whisper", captured["stt_device"].toolTip())
                    self.assertEqual(1, captured["stt_workers"].maximum())
                    self.assertEqual(1, captured["stt_workers"].value())
                    self.assertGreaterEqual(
                        captured["diarization_backend"].findText("ONNX алгоритм"),
                        0,
                    )
                    self.assertEqual(
                        -1,
                        captured["diarization_backend"].findText(
                            "Текущий ONNX алгоритм"
                        ),
                    )
                    self.assertIn("8192 токенов", captured["summary_context"].text())
                    self.assertIn("вход ≤ 7296", captured["summary_context"].text())
                    self.assertIn("ответ ≤ 640", captured["summary_context"].text())
                    self.assertEqual(8192, captured["summary_context_spin"].value())
                    self.assertEqual(6144, captured["summary_context_spin"].minimum())
                    self.assertEqual(32768, captured["summary_context_spin"].maximum())
                    self.assertGreaterEqual(
                        captured["stt_device"].findData("unsupported:geometry"),
                        0,
                    )
                    self.assertLessEqual(
                        captured["settings_content_width"],
                        captured["settings_viewport_width"],
                    )
                    self.assertEqual(0, captured["horizontal_scroll_maximum"])
                    for name, left, right, arrow_left, arrow_right in captured[
                        "visible_combo_bounds"
                    ]:
                        with self.subTest(combo=name or "anonymous"):
                            self.assertGreaterEqual(left, 0)
                            self.assertLessEqual(
                                right,
                                captured["settings_viewport_width"],
                            )
                            self.assertGreaterEqual(arrow_left, left)
                            self.assertLessEqual(arrow_right, right)
                            self.assertLessEqual(
                                arrow_right,
                                captured["settings_viewport_width"],
                            )
                finally:
                    window.close()

    def test_parakeet_file_model_preserves_cuda_for_live_whisper(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QComboBox, QDialogButtonBox

        from pretty_listener.settings import DEVICE_CUDA, load_transcription_settings
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.transcription import (
            WhisperDeviceChoice,
            WhisperRuntime,
            parakeet_runtime_descriptor,
        )
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())

                def resolve_runtime(model: str, mode: str, index=None):  # type: ignore[no-untyped-def]
                    if model == "parakeet":
                        return parakeet_runtime_descriptor()
                    if mode == DEVICE_CUDA:
                        return WhisperRuntime(
                            device="cuda",
                            compute_type="float16",
                            device_index=0 if index is None else index,
                            label="CUDA: Test GPU · float16",
                            reason="test CUDA runtime",
                        )
                    return WhisperRuntime(reason="test CPU runtime")

                def choose_cuda_and_apply() -> None:
                    active = app.activeModalWidget()
                    device = active.findChild(QComboBox, "sttDeviceCombo")
                    self.assertEqual("parakeet", active.findChild(
                        QComboBox,
                        "transcriptionModelCombo",
                    ).currentData())
                    self.assertTrue(device.isEnabled())
                    device.setCurrentIndex(device.findData("cuda:0"))
                    app.processEvents()
                    for button_box in active.findChildren(QDialogButtonBox):
                        apply_button = button_box.button(QDialogButtonBox.Apply)
                        if apply_button is not None:
                            apply_button.click()
                            return

                device_choices = [
                    WhisperDeviceChoice("auto", "Авто", device_mode="auto"),
                    WhisperDeviceChoice("cpu", "CPU", device_mode="cpu"),
                    WhisperDeviceChoice(
                        "cuda:0",
                        "CUDA 0: Test GPU · 12 GB VRAM",
                        device_mode="cuda",
                        device_index=0,
                    ),
                ]
                try:
                    window._confirm_model_load = lambda *_args, **_kwargs: False  # type: ignore[method-assign]
                    with (
                        mock.patch(
                            "pretty_listener.ui.list_whisper_devices",
                            return_value=device_choices,
                        ),
                        mock.patch.object(
                            window,
                            "_resolve_runtime_for_settings",
                            side_effect=lambda model: resolve_runtime(
                                model,
                                window.transcription_settings.device_mode,
                                window.transcription_settings.device_index,
                            ),
                        ),
                    ):
                        QTimer.singleShot(0, choose_cuda_and_apply)
                        window._open_settings_dialog()
                    app.processEvents()

                    saved = load_transcription_settings()
                    self.assertEqual(DEVICE_CUDA, saved.device_mode)
                    self.assertEqual(0, saved.device_index)
                    self.assertEqual("cuda", window.transcription.runtime.device)
                    self.assertEqual("cpu", window.media_import.runtime.device)
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_settings_context_preview_and_persistence_follow_selected_budget(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import (
            QApplication,
            QDialogButtonBox,
            QLabel,
            QSpinBox,
        )

        from pretty_listener.settings import load_summary_settings
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                captured: dict[str, str] = {}

                def fake_hardware_estimate(*_args, **kwargs):  # type: ignore[no-untyped-def]
                    context_tokens = int(kwargs.get("context_tokens", 8192))
                    kv_cache_memory_mb = context_tokens // 8
                    return SimpleNamespace(
                        label="CPU",
                        warning=(
                            "Памяти может не хватить при этом контексте."
                            if context_tokens > 8192
                            else None
                        ),
                        available_memory_mb=6144,
                        selected_vram_mb=None,
                        model_memory_mb=2500,
                        kv_cache_memory_mb=kv_cache_memory_mb,
                        runtime_memory_mb=700,
                        peak_memory_mb=3200 + kv_cache_memory_mb,
                        safety_reserve_mb=2048,
                        required_available_mb=5248 + kv_cache_memory_mb,
                    )

                def select_context_and_apply() -> None:
                    active = app.activeModalWidget()
                    spin = active.findChild(QSpinBox, "summaryContextSpin")
                    captured["memory_default"] = active.findChild(
                        QLabel,
                        "summaryMemoryValue",
                    ).text()
                    spin.setValue(16_384)
                    app.processEvents()
                    captured["allocation"] = active.findChild(
                        QLabel,
                        "summaryContextValue",
                    ).text()
                    captured["memory"] = active.findChild(
                        QLabel,
                        "summaryMemoryValue",
                    ).text()
                    captured["warning"] = active.findChild(
                        QLabel,
                        "summaryWarningValue",
                    ).text()
                    for button_box in active.findChildren(QDialogButtonBox):
                        apply_button = button_box.button(QDialogButtonBox.Apply)
                        if apply_button is not None:
                            apply_button.click()
                            return

                try:
                    window._confirm = lambda *_args, **_kwargs: True  # type: ignore[method-assign]
                    with mock.patch(
                        "pretty_listener.ui.estimate_summary_hardware",
                        side_effect=fake_hardware_estimate,
                    ) as estimate:
                        QTimer.singleShot(0, select_context_and_apply)
                        window._open_settings_dialog()
                    app.processEvents()

                    self.assertEqual(16_384, window.summary_settings.context_tokens)
                    self.assertEqual(16_384, load_summary_settings().context_tokens)
                    self.assertEqual(
                        16_384,
                        window._summary_generation_options()["context_tokens"],
                    )
                    self.assertEqual(
                        1280,
                        window._summary_generation_options()["max_tokens"],
                    )
                    self.assertIn("16384 токенов", captured["allocation"])
                    self.assertIn("вход ≤ 14592", captured["allocation"])
                    self.assertIn("ответ ≤ 1280", captured["allocation"])
                    self.assertIn("запас 512", captured["allocation"])
                    self.assertNotEqual(captured["memory_default"], captured["memory"])
                    self.assertIn("модель 2.4 GB", captured["memory"])
                    self.assertIn("KV-кэш 2.0 GB", captured["memory"])
                    self.assertIn("runtime 700 MB", captured["memory"])
                    self.assertIn("пик 5.1 GB", captured["memory"])
                    self.assertIn("безопасно нужно", captured["memory"])
                    self.assertIn("Памяти может не хватить", captured["warning"])
                    self.assertTrue(
                        any(
                            call.kwargs.get("context_tokens") == 16_384
                            for call in estimate.call_args_list
                        )
                    )
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_settings_applies_and_persists_black_interface_theme(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QComboBox, QDialogButtonBox

        from pretty_listener.settings import (
            LANGUAGE_ENGLISH,
            THEME_BLACK,
            load_ui_settings,
        )
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                # Theme persistence is independent of cloud session restore.
                # Avoid racing the startup restore with the modal Apply click.
                with mock.patch.object(
                    MainWindow,
                    "_restore_cloud_session",
                    return_value=None,
                ):
                    window = MainWindow(
                        repository=repository,
                        audio_backend=FakeAudioBackend(),
                    )
                notices: list[str] = []
                window._show_info = notices.append  # type: ignore[method-assign]

                def apply_black_theme() -> None:
                    active = app.activeModalWidget()
                    theme_combo = active.findChild(QComboBox, "interfaceThemeCombo")
                    theme_combo.setCurrentIndex(theme_combo.findData(THEME_BLACK))
                    language_combo = active.findChild(
                        QComboBox,
                        "interfaceLanguageCombo",
                    )
                    language_combo.setCurrentIndex(
                        language_combo.findData(LANGUAGE_ENGLISH)
                    )
                    for button_box in active.findChildren(QDialogButtonBox):
                        apply_button = button_box.button(QDialogButtonBox.Apply)
                        if apply_button is not None:
                            apply_button.click()
                            return

                try:
                    QTimer.singleShot(0, apply_black_theme)
                    window._open_settings_dialog()
                    app.processEvents()

                    self.assertEqual(THEME_BLACK, window.ui_settings.theme_mode)
                    self.assertEqual(THEME_BLACK, window._applied_theme_mode)
                    self.assertEqual(THEME_BLACK, load_ui_settings().theme_mode)
                    self.assertEqual(
                        LANGUAGE_ENGLISH,
                        load_ui_settings().language_mode,
                    )
                    self.assertTrue(notices)
                    self.assertNotEqual(
                        window._theme_colors("blue")["app_bg"],
                        window._theme_colors("black")["app_bg"],
                    )
                finally:
                    window.close()

    def test_explicit_english_language_localizes_main_interface_on_start(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QComboBox

        from pretty_listener.settings import (
            LANGUAGE_ENGLISH,
            UiSettings,
            save_ui_settings,
        )
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                save_ui_settings(UiSettings(language_mode=LANGUAGE_ENGLISH))
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    self.assertEqual(LANGUAGE_ENGLISH, window._interface_language)
                    self.assertEqual("Dialogs", window.dialog_panel.findChild(
                        type(window.status_label), "sectionTitle"
                    ).text())
                    self.assertEqual("Transcribe", window.recognize_button.text())
                    self.assertEqual("Chat", window.chat_tab_button.text())
                    self.assertEqual("Speakers", window.speakers_tab_button.text())
                    self.assertEqual("Summary", window.summary_tab_button.text())
                    self.assertEqual("Search chat", window.chat_search_input.placeholderText())
                    self.assertEqual(
                        "Name",
                        window.speakers_table.horizontalHeaderItem(1).text(),
                    )

                    def select_folder() -> None:
                        active = app.activeModalWidget()
                        combo = active.findChild(QComboBox)
                        combo.setCurrentIndex(1)
                        active.accept()

                    QTimer.singleShot(0, select_folder)
                    selected, accepted = window._get_item(
                        "Что распознать:",
                        ["Файл", "Папка"],
                    )
                    self.assertTrue(accepted)
                    self.assertEqual("Папка", selected)
                finally:
                    window.close()

    def test_new_interface_languages_localize_main_navigation(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.settings import UiSettings, save_ui_settings
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        _app = QApplication.instance() or QApplication([])
        cases = (
            ("de", "Dialoge", "Transkribieren", "Sprecher", "Zusammenfassung"),
            ("fr", "Dialogues", "Transcrire", "Intervenants", "Résumé"),
            ("it", "Dialoghi", "Trascrivi", "Interlocutori", "Riepilogo"),
            ("es", "Diálogos", "Transcribir", "Interlocutores", "Resumen"),
            ("pt", "Diálogos", "Transcrever", "Interlocutores", "Resumo"),
        )
        for language, dialogs, transcribe, speakers, summary in cases:
            with self.subTest(language=language), tempfile.TemporaryDirectory() as temp_dir:
                with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                    save_ui_settings(UiSettings(language_mode=language))
                    repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                    window = MainWindow(
                        repository=repository,
                        audio_backend=FakeAudioBackend(),
                    )
                    try:
                        section_title = window.dialog_panel.findChild(
                            type(window.status_label),
                            "sectionTitle",
                        )
                        self.assertEqual(dialogs, section_title.text())
                        self.assertEqual(transcribe, window.recognize_button.text())
                        self.assertEqual(speakers, window.speakers_tab_button.text())
                        self.assertEqual(summary, window.summary_tab_button.text())
                    finally:
                        window.close()

    def test_recognize_button_and_control_states(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.config import MODEL_CHOICES
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow, recognition_dialog_title

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    self.assertEqual("Распознать", window.recognize_button.text())
                    self.assertEqual("● Старт", window.start_button.text())
                    self.assertEqual("Ⅱ Пауза", window.pause_button.text())
                    self.assertEqual("■ Стоп", window.stop_button.text())
                    self.assertEqual("⚙", window.settings_button.text())
                    self.assertEqual("Чат", window.chat_tab_button.text())
                    self.assertEqual("Собеседники", window.speakers_tab_button.text())
                    self.assertEqual("Скачивание", window.download_tab_button.text())
                    self.assertEqual("Саммери", window.summary_tab_button.text())
                    self.assertFalse(window.tabs.tabBar().isVisible())
                    self.assertFalse(hasattr(window, "export_settings_button"))
                    self.assertEqual("Скачать", window.export_save_button.text())
                    self.assertEqual(
                        ["Чат", "Собеседники", "Скачивание", "Саммери"],
                        [
                            window.tabs.tabText(index)
                            for index in range(window.tabs.count())
                        ],
                    )
                    self.assertEqual(
                        "Подготовить саммери",
                        window.prepare_summary_button.text(),
                    )
                    self.assertTrue(window.export_format_checkboxes["txt"].isChecked())
                    self.assertIn(
                        "Не добавлять",
                        [
                            window.export_time_combo.itemText(index)
                            for index in range(window.export_time_combo.count())
                        ],
                    )
                    self.assertIn(
                        "Не добавлять",
                        [
                            window.export_speaker_combo.itemText(index)
                            for index in range(window.export_speaker_combo.count())
                        ],
                    )
                    self.assertEqual(
                        list(MODEL_CHOICES),
                        [
                            window.model_combo.itemText(index)
                            for index in range(window.model_combo.count())
                        ],
                    )
                    self.assertEqual("CPU · Parakeet Q8", window.runtime_label.text())
                    self.assertIn("workers", window.settings_summary_label.text())
                    self.assertIn(
                        "Parakeet TDT v3 Q8",
                        window.settings_summary_label.text(),
                    )
                    self.assertEqual("Обработка: idle", window.processing_progress.format())
                    self.assertTrue(window.recognize_button.isEnabled())
                    self.assertTrue(window.settings_button.isEnabled())
                    self.assertFalse(window.start_button.isEnabled())
                    self.assertFalse(window.export_save_button.isEnabled())
                    self.assertFalse(hasattr(window, "rebuild_speakers_button"))
                    self.assertFalse(window.rename_dialog_button.isEnabled())
                    self.assertFalse(window.delete_dialog_button.isEnabled())

                    self.assertEqual(0, window.tabs.currentIndex())
                    window.speakers_tab_button.click()
                    self.assertEqual(1, window.tabs.currentIndex())
                    self.assertTrue(window.speakers_tab_button.property("active"))
                    window.download_tab_button.click()
                    self.assertEqual(2, window.tabs.currentIndex())
                    self.assertTrue(window.download_tab_button.property("active"))
                    window.summary_tab_button.click()
                    self.assertEqual(3, window.tabs.currentIndex())
                    self.assertTrue(window.summary_tab_button.property("active"))
                    window.chat_tab_button.click()
                    self.assertEqual(0, window.tabs.currentIndex())
                    self.assertTrue(window.chat_tab_button.property("active"))

                    dialog = repository.create_dialog("Smoke")
                    window._load_dialogs(select_dialog_id=dialog.id, load_chat=True)
                    self.assertTrue(window.start_button.isEnabled())
                    self.assertTrue(window.rename_dialog_button.isEnabled())
                    self.assertTrue(window.delete_dialog_button.isEnabled())
                    self.assertTrue(window.export_save_button.isEnabled())
                    self.assertTrue(window.prepare_summary_button.isEnabled())

                    window._importing_media = True
                    window._update_start_enabled()
                    self.assertFalse(window.start_button.isEnabled())
                    self.assertFalse(window.recognize_button.isEnabled())
                    self.assertFalse(window.rename_dialog_button.isEnabled())
                    self.assertFalse(window.delete_dialog_button.isEnabled())
                    self.assertFalse(window.export_save_button.isEnabled())
                    self.assertFalse(window.prepare_summary_button.isEnabled())

                    window._import_paused = True
                    window._update_start_enabled()
                    self.assertTrue(window.start_button.isEnabled())
                    self.assertTrue(window.stop_button.isEnabled())

                    window._importing_media = False
                    window._import_paused = False
                    window._model_loading = True
                    window._update_start_enabled()
                    self.assertFalse(window.start_button.isEnabled())
                    self.assertFalse(window.pause_button.isEnabled())
                    self.assertFalse(window.stop_button.isEnabled())
                    self.assertFalse(window.recognize_button.isEnabled())
                    self.assertFalse(window.model_combo.isEnabled())
                    self.assertFalse(window.settings_button.isEnabled())
                    self.assertFalse(window.export_save_button.isEnabled())
                    self.assertFalse(window.prepare_summary_button.isEnabled())

                    window._active_model_download_job_id = "download-job"
                    window._update_start_enabled()
                    self.assertTrue(window.stop_button.isEnabled())
                    self.assertTrue(window.export_save_button.isEnabled())
                    self.assertFalse(window.start_button.isEnabled())

                    window._model_loading = False
                    window._active_model_download_job_id = None
                    window._summary_running = True
                    window._update_start_enabled()
                    self.assertFalse(window.start_button.isEnabled())
                    self.assertFalse(window.pause_button.isEnabled())
                    self.assertTrue(window.stop_button.isEnabled())
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

        self.assertEqual(
            "call · 01.06.2026 15:45",
            recognition_dialog_title("call", datetime(2026, 6, 1, 15, 45)),
        )

    def test_stop_button_stops_running_summary(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.summary import DialogSummaryService
        from pretty_listener.ui import MainWindow

        class FakeSummaryBackend:
            def __init__(self) -> None:
                self.closed = False

            def close(self) -> None:
                self.closed = True

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    fake_backend = FakeSummaryBackend()
                    window.summary_service = DialogSummaryService(fake_backend)
                    window._summary_running = True
                    window._summary_job_id = "summary-job"
                    window._summary_future = concurrent.futures.Future()

                    window._stop_current_work()

                    self.assertTrue(fake_backend.closed)
                    self.assertFalse(window._summary_running)
                    self.assertIsNone(window._summary_job_id)
                    self.assertIn("summary-job", window._stopped_summary_job_ids)
                    self.assertEqual(
                        "Саммери остановлено.",
                        window.summary_text.toPlainText(),
                    )
                    self.assertFalse(window.stop_button.isEnabled())
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_transcribed_turn_events_are_idempotent_and_late_safe(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.models import (
            TranscribedTurnResult,
            TranscriptionResult,
        )
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    dialog_id = repository.create_dialog("Smoke").id
                    job_id = "media-test"
                    window._job_dialog_ids[job_id] = dialog_id
                    window._job_speaker_assignments[job_id] = {}
                    result = TranscriptionResult(
                        source="remote",
                        started_at=1.0,
                        ended_at=2.0,
                        recognized_at=3.0,
                        language="ru",
                        language_probability=0.9,
                        text="hello",
                        device_name="media:test.mp4",
                    )
                    event = TranscribedTurnResult(
                        job_id=job_id,
                        dialog_id=dialog_id,
                        result=result,
                        file_index=1,
                        turn_index=1,
                        total_turns=1,
                    )

                    window._handle_transcribed_turn(event)
                    window._handle_transcribed_turn(event)
                    self.assertEqual(1, len(repository.list_utterances(dialog_id)))

                    window._finish_processing_job(job_id)
                    late_event = TranscribedTurnResult(
                        job_id=job_id,
                        dialog_id=dialog_id,
                        result=TranscriptionResult(
                            source="remote",
                            started_at=3.0,
                            ended_at=4.0,
                            recognized_at=5.0,
                            language="ru",
                            language_probability=0.9,
                            text="late",
                            device_name="media:test.mp4",
                        ),
                        file_index=1,
                        turn_index=2,
                        total_turns=2,
                    )
                    window._handle_transcribed_turn(late_event)
                    self.assertEqual(1, len(repository.list_utterances(dialog_id)))
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_parallel_turn_results_are_inserted_in_turn_order(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.models import TranscribedTurnResult, TranscriptionResult
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                dialog_id = repository.create_dialog("Ordered").id
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    window._load_dialogs(select_dialog_id=dialog_id)
                    job_id = "parallel-order"
                    window._job_dialog_ids[job_id] = dialog_id
                    window._job_speaker_assignments[job_id] = {}

                    def event(index: int) -> TranscribedTurnResult:
                        return TranscribedTurnResult(
                            job_id=job_id,
                            dialog_id=dialog_id,
                            result=TranscriptionResult(
                                source="remote",
                                started_at=float(index),
                                ended_at=float(index) + 0.5,
                                recognized_at=10.0 + index,
                                language="ru",
                                language_probability=0.9,
                                text=f"turn {index}",
                            ),
                            file_index=1,
                            turn_index=index,
                            total_turns=3,
                        )

                    window._handle_transcribed_turn(event(3))
                    self.assertEqual([], repository.list_utterances(dialog_id))
                    window._handle_transcribed_turn(event(1))
                    self.assertEqual(
                        ["turn 1"],
                        [row.text for row in repository.list_utterances(dialog_id)],
                    )
                    window._handle_transcribed_turn(event(2))

                    raw_rows = repository._conn.execute(
                        "SELECT text FROM utterances WHERE dialog_id = ? ORDER BY id",
                        (dialog_id,),
                    ).fetchall()
                    self.assertEqual(
                        ["turn 1", "turn 2", "turn 3"],
                        [row["text"] for row in raw_rows],
                    )
                    self.assertEqual(
                        ["turn 1", "turn 2", "turn 3"],
                        [row.text for row in window.chat.utterances],
                    )
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_chat_search_counts_highlights_and_wraps(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.models import TranscriptionResult
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                dialog = repository.create_dialog("Search")
                for index, text in enumerate(
                    [
                        "Hello <tag> & мир",
                        "hello again hello",
                        "nothing here",
                    ],
                    start=1,
                ):
                    repository.insert(
                        TranscriptionResult(
                            source="remote",
                            started_at=float(index),
                            ended_at=float(index) + 1,
                            recognized_at=float(index) + 2,
                            language="ru",
                            language_probability=0.9,
                            text=text,
                        ),
                        dialog.id,
                    )
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    window._load_dialogs(select_dialog_id=dialog.id, load_chat=True)
                    self.assertEqual("Поиск в чате", window.chat_search_input.placeholderText())
                    self.assertFalse(hasattr(window, "chat_search_clear_button"))
                    self.assertEqual("0/0", window.chat_search_count_label.text())
                    self.assertFalse(window.chat_search_next_button.isEnabled())

                    window.chat_search_input.setText("HELLO")
                    app.processEvents()

                    self.assertEqual("1/3", window.chat_search_count_label.text())
                    self.assertTrue(window.chat_search_next_button.isEnabled())
                    first_bubble = window._chat_bubbles_by_utterance_id[1]
                    self.assertIn("&lt;tag&gt; &amp;", first_bubble.text_label.text())
                    self.assertIn("background-color", first_bubble.text_label.text())

                    window._go_to_previous_chat_search_match()
                    self.assertEqual("3/3", window.chat_search_count_label.text())
                    window._go_to_next_chat_search_match()
                    self.assertEqual("1/3", window.chat_search_count_label.text())

                    window.chat_search_input.setText("absent")
                    app.processEvents()
                    self.assertEqual("0/0", window.chat_search_count_label.text())
                    self.assertEqual("miss", window.chat_search_input.property("searchState"))

                    window.chat_search_input.clear()
                    app.processEvents()
                    self.assertEqual("", window.chat_search_input.text())
                    self.assertEqual("0/0", window.chat_search_count_label.text())
                    self.assertFalse(window.chat_search_next_button.isEnabled())
                    self.assertNotIn("background-color", first_bubble.text_label.text())
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_chat_search_layout_resizes_between_fixed_buttons(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    window.show()
                    app.processEvents()
                    window.resize(860, 720)
                    app.processEvents()
                    narrow_width = window.chat_search_input.width()
                    next_width = window.chat_search_next_button.width()

                    window.resize(1200, 720)
                    app.processEvents()
                    wide_width = window.chat_search_input.width()

                    window.resize(860, 720)
                    app.processEvents()
                    narrow_again_width = window.chat_search_input.width()

                    self.assertGreater(wide_width, narrow_width)
                    self.assertLessEqual(abs(narrow_again_width - narrow_width), 4)
                    self.assertEqual(next_width, window.chat_search_next_button.width())
                    self.assertGreater(window.chat_search_previous_button.width(), 0)
                    self.assertGreater(window.chat_search_next_button.width(), 0)
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_dialog_sidebar_resizes_with_splitter_and_persists_width(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.settings import load_ui_settings
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    window.resize(1200, 720)
                    window.show()
                    app.processEvents()

                    window.main_splitter.setSizes([10_000, 1])
                    app.processEvents()
                    self.assertGreaterEqual(
                        window.main_panel.width(),
                        window.main_panel.minimumWidth(),
                    )
                    self.assertGreater(window.main_splitter.handleWidth(), 0)

                    window.main_splitter.setSizes([500, 650])
                    app.processEvents()
                    saved_width = window.main_splitter.sizes()[0]
                    self.assertGreater(saved_width, 300)
                    window._schedule_sidebar_width_save()
                    window._persist_sidebar_width()
                    self.assertEqual(
                        saved_width,
                        load_ui_settings().dialog_sidebar_width,
                    )
                finally:
                    window.close()

                repository = TranscriptRepository(Path(temp_dir) / "ui-2.sqlite3")
                restored = MainWindow(
                    repository=repository,
                    audio_backend=FakeAudioBackend(),
                )
                try:
                    restored.show()
                    app.processEvents()
                    expected_width = min(
                        saved_width,
                        restored.main_splitter.width()
                        - restored.main_splitter.handleWidth()
                        - restored.main_panel.minimumWidth(),
                    )
                    self.assertLessEqual(
                        abs(restored.main_splitter.sizes()[0] - expected_width),
                        1,
                    )
                    restored.resize(1200, 720)
                    app.processEvents()
                    self.assertLessEqual(
                        abs(restored.main_splitter.sizes()[0] - saved_width),
                        1,
                    )
                finally:
                    restored.close()
        app.processEvents()

    def test_popup_height_tracks_its_content(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QDialogButtonBox

        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())

                def popup_height(message: str) -> int:
                    dialog = window._make_popup_dialog()
                    layout = window._make_popup_layout(dialog)
                    layout.addWidget(window._make_popup_label(message))
                    layout.addWidget(QDialogButtonBox(QDialogButtonBox.Ok))
                    window._fit_popup_to_content(dialog)
                    return dialog.height()

                try:
                    short_height = popup_height("Название диалога:")
                    long_height = popup_height(" ".join(["Подробное сообщение"] * 30))
                    self.assertLess(short_height, 220)
                    self.assertGreater(long_height, short_height)
                finally:
                    window.close()
        app.processEvents()

    def test_delete_multiple_selected_speaker_labels(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.models import TranscriptionResult
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                dialog_id = repository.create_dialog("Speakers").id
                repository.insert(
                    TranscriptionResult(
                        source="remote",
                        started_at=1.0,
                        ended_at=2.0,
                        recognized_at=3.0,
                        language="ru",
                        language_probability=0.9,
                        text="first",
                        speaker_voiceprint=[1.0, 0.0],
                    ),
                    dialog_id,
                )
                repository.insert(
                    TranscriptionResult(
                        source="remote",
                        started_at=4.0,
                        ended_at=5.0,
                        recognized_at=6.0,
                        language="ru",
                        language_probability=0.9,
                        text="second",
                        speaker_voiceprint=[0.0, 1.0],
                    ),
                    dialog_id,
                )
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                messages: list[str] = []
                try:
                    window._load_dialogs(select_dialog_id=dialog_id, load_chat=True)
                    window._load_speakers()
                    self.assertEqual("Удалить метки", window.delete_speaker_button.text())
                    window.speakers_table.item(0, 0).setSelected(True)
                    window.speakers_table.item(1, 0).setSelected(True)
                    window._confirm = lambda message: messages.append(message) or True

                    window._delete_selected_speaker_label()

                    rows = repository.list_utterances(dialog_id)
                    self.assertEqual(
                        "Вы хотите удалить 2 собеседников, вы уверены?",
                        messages[0],
                    )
                    self.assertEqual(["first", "second"], [row.text for row in rows])
                    self.assertEqual([None, None], [row.speaker_id for row in rows])
                    self.assertEqual([], repository.list_speakers())
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_model_download_progress_updates_ui(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.models import ModelLoadProgress
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    window._model_loading = True
                    window._model_load_started_at = 0.0
                    event = ModelLoadProgress(
                        model_size="turbo",
                        stage="downloading",
                        downloaded_bytes=512 * 1024 * 1024,
                        total_bytes=1024 * 1024 * 1024,
                        detail="Скачивание модели",
                        updated_at=1.0,
                        speed_bps=8 * 1024 * 1024,
                        eta_seconds=64,
                        route="direct",
                        engine="http",
                        retry_count=2,
                        resumed_bytes=128 * 1024 * 1024,
                    )

                    window._handle_model_load_progress(event)

                    self.assertEqual(50, window.processing_progress.value())
                    self.assertIn("Скачивание turbo", window.processing_progress.format())
                    self.assertIn("512.0 MB", window.processing_detail_label.text())
                    self.assertIn("8.0 MB/s", window.processing_detail_label.text())
                    self.assertIn("HTTP", window.processing_detail_label.text())
                    self.assertIn("direct", window.processing_detail_label.text())
                    self.assertIn("продолжено с 128.0 MB", window.processing_detail_label.text())
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_unavailable_ollama_setting_falls_back_to_builtin(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.settings import SummarySettings
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.summary import (
            BuiltinGgufSummaryService,
            SUMMARY_BACKEND_BUILTIN_GGUF,
            SUMMARY_BACKEND_OLLAMA,
        )
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with (
                mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}),
                mock.patch("pretty_listener.ui.ollama_service_available", return_value=False),
            ):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    window._apply_summary_settings(
                        SummarySettings(backend=SUMMARY_BACKEND_OLLAMA)
                    )

                    self.assertEqual(
                        SUMMARY_BACKEND_BUILTIN_GGUF,
                        window.summary_settings.backend,
                    )
                    self.assertIsInstance(
                        window.summary_service.backend,
                        BuiltinGgufSummaryService,
                    )
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_model_preload_without_followup_reports_ready(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.transcription import WhisperRuntime
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    runtime = WhisperRuntime()
                    window.model_combo.setCurrentText("small")
                    key = window._model_key("small", runtime)
                    window._model_loading = True
                    window._model_load_started_at = 1.0
                    window._model_load_model = "small"
                    window._model_load_key = key
                    window._model_load_active_generation = 1
                    window._pending_after_model_load = None

                    window._on_model_load_ready((1, key, runtime))

                    self.assertEqual("Модель small готова", window.status_label.text())
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_cached_stt_model_confirmation_does_not_claim_download(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.transcription import WhisperRuntime
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    captured: dict[str, str] = {}
                    window._confirm = lambda message: captured.setdefault("message", message) or True  # type: ignore[method-assign]

                    with mock.patch("pretty_listener.ui.whisper_model_is_cached", return_value=True):
                        self.assertTrue(
                            window._confirm_model_load(
                                "small",
                                WhisperRuntime(),
                                "live-записи",
                            )
                        )

                    self.assertIn("уже найдена в локальном кэше", captured["message"])
                    self.assertIn("Скачивание не потребуется", captured["message"])
                    self.assertNotIn("Примерный размер скачивания", captured["message"])
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_missing_stt_model_confirmation_mentions_download(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.transcription import WhisperRuntime
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    captured: dict[str, str] = {}
                    window._confirm = lambda message: captured.setdefault("message", message) or True  # type: ignore[method-assign]

                    with mock.patch("pretty_listener.ui.whisper_model_is_cached", return_value=False):
                        self.assertTrue(
                            window._confirm_model_load(
                                "small",
                                WhisperRuntime(),
                                "live-записи",
                            )
                        )

                    self.assertIn("нужно скачать и загрузить", captured["message"])
                    self.assertIn("Примерный размер скачивания", captured["message"])
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_live_start_and_file_import_request_their_separate_models(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                dialog_id = repository.create_dialog("Model routing").id
                window = MainWindow(
                    repository=repository,
                    audio_backend=FakeAudioBackend(),
                )
                media_path = Path(temp_dir) / "recording.wav"
                media_path.write_bytes(b"")
                try:
                    window._load_dialogs(select_dialog_id=dialog_id, load_chat=True)
                    with mock.patch.object(
                        window,
                        "_ensure_model_loaded_then",
                    ) as ensure_live:
                        window.start_listening()

                    self.assertEqual(
                        "turbo",
                        ensure_live.call_args.kwargs["model_size"],
                    )

                    with (
                        mock.patch("pretty_listener.ui.missing_media_tools", return_value=[]),
                        mock.patch.object(
                            window,
                            "_get_item",
                            return_value=("Файл", True),
                        ),
                        mock.patch(
                            "pretty_listener.ui.QFileDialog.getOpenFileName",
                            return_value=(str(media_path), ""),
                        ),
                        mock.patch.object(
                            window,
                            "_ensure_model_loaded_then",
                        ) as ensure_file,
                    ):
                        window._recognize_media()

                    self.assertEqual(
                        "parakeet",
                        ensure_file.call_args.kwargs["model_size"],
                    )
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_live_service_ignores_file_worker_limit(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(
                    repository=repository,
                    audio_backend=FakeAudioBackend(),
                )
                try:
                    with mock.patch.object(
                        window,
                        "_transcription_worker_count",
                        return_value=8,
                    ):
                        live = window._new_transcription_service(
                            "turbo",
                            live_mode=True,
                        )
                        file_service = window._new_transcription_service(
                            "turbo",
                            live_mode=False,
                        )

                    self.assertEqual(1, live.max_workers)
                    self.assertTrue(live.live_mode)
                    self.assertEqual(8, file_service.max_workers)
                    self.assertFalse(file_service.live_mode)
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_same_model_switch_from_live_to_file_does_not_reuse_live_pool(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(
                    repository=repository,
                    audio_backend=FakeAudioBackend(),
                )
                try:
                    runtime = window._runtime_for_model("turbo")
                    key = window._model_key("turbo", runtime)
                    window._preloaded_model_keys.add(key)
                    window.transcription = SimpleNamespace(
                        model_size="turbo",
                        live_mode=True,
                    )
                    after_load = mock.Mock()
                    with (
                        mock.patch.object(
                            window,
                            "_confirm_model_load",
                            return_value=True,
                        ),
                        mock.patch.object(window, "_begin_model_load") as begin_load,
                    ):
                        window._ensure_model_loaded_then(
                            "file",
                            after_load,
                            model_size="turbo",
                            live_mode=False,
                        )

                    after_load.assert_not_called()
                    begin_load.assert_called_once_with(
                        "turbo",
                        runtime,
                        key,
                        live_mode=False,
                    )
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_parakeet_ui_uses_nemo_install_path_not_whisper_helpers(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(
                    repository=repository,
                    audio_backend=FakeAudioBackend(),
                )
                try:
                    captured: dict[str, str] = {}
                    window._confirm = (  # type: ignore[method-assign]
                        lambda message: captured.setdefault("message", message) or True
                    )
                    runtime = window._runtime_for_model("parakeet")
                    self.assertEqual("q8_0", runtime.compute_type)
                    self.assertIn("Parakeet", runtime.label)

                    with (
                        mock.patch(
                            "pretty_listener.ui.verify_parakeet_install",
                            return_value={"ready": True},
                        ) as verify,
                        mock.patch(
                            "pretty_listener.ui.whisper_model_is_cached",
                            side_effect=AssertionError(
                                "Parakeet must not query the Whisper cache"
                            ),
                        ),
                    ):
                        self.assertTrue(
                            window._confirm_model_load(
                                "parakeet",
                                runtime,
                                "распознавания файла",
                            )
                        )

                    verify.assert_called_once_with()
                    self.assertIn(
                        "установка Parakeet и NeMo-Speech готова",
                        captured["message"],
                    )
                    self.assertIn(
                        "загружается один раз на каждое задание",
                        captured["message"],
                    )

                    key = window._model_key("parakeet", runtime)
                    with (
                        mock.patch.object(window, "_stop_worker_service"),
                        mock.patch.object(window, "_begin_parakeet_install") as install,
                        mock.patch(
                            "pretty_listener.ui.whisper_model_cached_path",
                            side_effect=AssertionError(
                                "Parakeet must not query the Whisper model path"
                            ),
                        ),
                        mock.patch(
                            "pretty_listener.ui.whisper_model_download_request",
                            side_effect=AssertionError(
                                "Parakeet must not create a Whisper download"
                            ),
                        ),
                    ):
                        window._begin_model_load("parakeet", runtime, key)

                    install.assert_called_once_with("parakeet", runtime, key)
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_remote_live_uses_one_attributed_batch_with_arbitrary_result_count(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.models import AudioBatch, SpeakerTurn, TranscriptionResult
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        class FakeTranscription:
            def __init__(self) -> None:
                self.future: concurrent.futures.Future[
                    list[TranscriptionResult]
                ] = concurrent.futures.Future()
                self.batch: AudioBatch | None = None
                self.turns: list[SpeakerTurn] = []
                self.kwargs: dict[str, object] = {}
                self.submission_count = 0

            def submit_live_attributed(
                self,
                batch: AudioBatch,
                turns: list[SpeakerTurn],
                **kwargs: object,
            ) -> concurrent.futures.Future[list[TranscriptionResult]]:
                self.submission_count += 1
                self.batch = batch
                self.turns = list(turns)
                self.kwargs = dict(kwargs)
                return self.future

            def submit_turns(self, turns, **kwargs):  # type: ignore[no-untyped-def]
                raise AssertionError("Live remote must not decode pre-cut turns")

            def submit_turn(self, turn, **kwargs):  # type: ignore[no-untyped-def]
                raise AssertionError("Live remote must not decode individual turns")

            def drain_events(self):  # type: ignore[no-untyped-def]
                return []

            def stop(self, wait: bool = True) -> None:
                pass

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(
                    repository=repository,
                    audio_backend=FakeAudioBackend(),
                )
                try:
                    dialog_id = repository.create_dialog("Live attributed").id
                    job_id = "live-attributed"
                    batch = AudioBatch(
                        source="remote",
                        started_at=0.0,
                        ended_at=4.0,
                        sample_rate=16_000,
                        pcm_bytes=b"\0" * 128_000,
                        device_name="monitor",
                    )
                    turns = [
                        SpeakerTurn(
                            source="remote",
                            started_at=float(index),
                            ended_at=float(index + 1),
                            sample_rate=16_000,
                            pcm_bytes=b"\0" * 32_000,
                            local_cluster_id=index,
                        )
                        for index in (1, 2)
                    ]
                    # Timed-word attribution may merge or split diarization turns;
                    # result count is deliberately different from turn count.
                    results = [
                        TranscriptionResult(
                            source="remote",
                            started_at=1.0,
                            ended_at=3.0,
                            recognized_at=4.0,
                            language="en",
                            language_probability=1.0,
                            text="one attributed result",
                            local_cluster_id=1,
                        )
                    ]
                    fake = FakeTranscription()
                    window.transcription = fake  # type: ignore[assignment]
                    window._live_batches_by_job[job_id] = batch
                    window._job_dialog_ids[job_id] = dialog_id
                    window._job_speaker_assignments[job_id] = {1: None, 2: None}
                    window._finalize_dialog_speakers = mock.Mock()  # type: ignore[method-assign]
                    window._finish_processing_job = mock.Mock()  # type: ignore[method-assign]

                    with mock.patch.object(
                        window,
                        "_coalesce_speaker_turns",
                        return_value=turns,
                    ):
                        window._on_live_analysis_ready((turns, dialog_id, job_id))

                    self.assertIs(batch, fake.batch)
                    self.assertEqual(1, fake.submission_count)
                    self.assertEqual(turns, fake.turns)
                    self.assertEqual(dialog_id, fake.kwargs["dialog_id"])
                    self.assertEqual(job_id, fake.kwargs["job_id"])

                    fake.future.set_result(results)
                    app.processEvents()

                    self.assertEqual(
                        [result.text for result in results],
                        [row.text for row in repository.list_utterances(dialog_id)],
                    )
                    self.assertFalse(window._live_active_turns)
                    self.assertNotIn(job_id, window._live_batches_by_job)
                    window._finish_processing_job.assert_called_once_with(job_id)
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_self_live_batch_keeps_direct_transcription_path(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.models import AudioBatch, TranscriptionResult
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        class FakeTranscription:
            def __init__(self) -> None:
                self.future: concurrent.futures.Future[TranscriptionResult] = (
                    concurrent.futures.Future()
                )
                self.calls: list[tuple[AudioBatch, dict[str, object]]] = []

            def submit(
                self,
                batch: AudioBatch,
                **kwargs: object,
            ) -> concurrent.futures.Future[TranscriptionResult]:
                self.calls.append((batch, dict(kwargs)))
                return self.future

            def submit_batch_analysis(self, *args, **kwargs):  # type: ignore[no-untyped-def]
                raise AssertionError("Self audio must not run remote diarization")

            def submit_live_attributed(self, *args, **kwargs):  # type: ignore[no-untyped-def]
                raise AssertionError("Self audio must stay on direct transcription")

            def drain_events(self):  # type: ignore[no-untyped-def]
                return []

            def stop(self, wait: bool = True) -> None:
                pass

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                dialog_id = repository.create_dialog("Self live").id
                window = MainWindow(
                    repository=repository,
                    audio_backend=FakeAudioBackend(),
                )
                fake = FakeTranscription()
                window.transcription = fake  # type: ignore[assignment]
                window._active_dialog_id = dialog_id
                batch = AudioBatch(
                    source="self",
                    started_at=1.0,
                    ended_at=2.0,
                    sample_rate=16_000,
                    pcm_bytes=b"\0" * 32_000,
                    device_name="microphone",
                )
                try:
                    with mock.patch.object(
                        window,
                        "_new_job_id",
                        return_value="live-self",
                    ):
                        window._on_batch_ready(batch)

                    self.assertEqual(1, len(fake.calls))
                    submitted_batch, kwargs = fake.calls[0]
                    self.assertIs(batch, submitted_batch)
                    self.assertEqual(dialog_id, kwargs["dialog_id"])
                    self.assertEqual("live-self", kwargs["job_id"])
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_mp4_single_mono_stream_imports_without_audio_prompt(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.media_import import AudioStreamInfo
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(
                    repository=repository,
                    audio_backend=FakeAudioBackend(),
                )
                stream = AudioStreamInfo(
                    stream_index=2,
                    audio_ordinal=0,
                    codec_name="aac",
                    channels=1,
                    channel_layout="mono",
                    is_default=True,
                )
                try:
                    with (
                        mock.patch(
                            "pretty_listener.ui.probe_media_audio_streams",
                            return_value=[stream],
                        ),
                        mock.patch.object(window, "_get_item") as prompt,
                        mock.patch.object(window, "_start_media_import") as start,
                    ):
                        window._create_file_import_after_model(
                            Path(temp_dir) / "mono.mp4"
                        )

                    prompt.assert_not_called()
                    start.assert_called_once()
                    items = start.call_args.args[0]
                    self.assertEqual(1, len(items))
                    self.assertEqual(2, items[0].audio_plan.stream_index)
                    self.assertEqual(0, items[0].audio_plan.audio_ordinal)
                    self.assertIsNone(items[0].audio_plan.channel_index)
                    self.assertEqual("primary_downmix", items[0].audio_plan.reason)
                    self.assertEqual(1, len(repository.list_dialogs()))
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_mp4_multistream_auto_uses_default_audio_stream(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.media_import import AudioStreamInfo
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(
                    repository=repository,
                    audio_backend=FakeAudioBackend(),
                )
                commentary = AudioStreamInfo(
                    stream_index=2,
                    audio_ordinal=0,
                    codec_name="aac",
                    channels=1,
                    channel_layout="mono",
                    language="en",
                    title="Commentary",
                    is_default=False,
                )
                default = AudioStreamInfo(
                    stream_index=5,
                    audio_ordinal=1,
                    codec_name="aac",
                    channels=1,
                    channel_layout="mono",
                    language="ru",
                    title="Meeting",
                    is_default=True,
                )
                prompt_calls: list[tuple[str, list[str]]] = []

                def choose_default(label: str, choices: list[str]):
                    prompt_calls.append((label, choices))
                    return choices[0], True

                try:
                    with (
                        mock.patch(
                            "pretty_listener.ui.probe_media_audio_streams",
                            return_value=[commentary, default],
                        ),
                        mock.patch.object(
                            window,
                            "_get_item",
                            side_effect=choose_default,
                        ),
                        mock.patch.object(window, "_start_media_import") as start,
                    ):
                        window._create_file_import_after_model(
                            Path(temp_dir) / "meeting.mp4"
                        )

                    self.assertEqual(1, len(prompt_calls))
                    self.assertEqual(
                        "Как импортировать аудио из контейнера:",
                        prompt_calls[0][0],
                    )
                    self.assertEqual(
                        "Авто: основная аудиодорожка · mono mix",
                        prompt_calls[0][1][0],
                    )
                    items = start.call_args.args[0]
                    self.assertEqual(1, len(items))
                    self.assertEqual(5, items[0].audio_plan.stream_index)
                    self.assertEqual(1, items[0].audio_plan.audio_ordinal)
                    self.assertIsNone(items[0].audio_plan.channel_index)
                    self.assertEqual(1, len(repository.list_dialogs()))
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_mp4_explicit_all_streams_creates_separate_plans_and_dialogs(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.media_import import AudioStreamInfo
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(
                    repository=repository,
                    audio_backend=FakeAudioBackend(),
                )
                streams = [
                    AudioStreamInfo(
                        stream_index=2,
                        audio_ordinal=0,
                        codec_name="aac",
                        channels=1,
                        channel_layout="mono",
                        title="Room",
                        is_default=True,
                    ),
                    AudioStreamInfo(
                        stream_index=5,
                        audio_ordinal=1,
                        codec_name="opus",
                        channels=1,
                        channel_layout="mono",
                        title="Remote",
                    ),
                ]
                try:
                    with (
                        mock.patch(
                            "pretty_listener.ui.probe_media_audio_streams",
                            return_value=streams,
                        ),
                        mock.patch.object(
                            window,
                            "_get_item",
                            return_value=(
                                "Все аудиодорожки · отдельные диалоги",
                                True,
                            ),
                        ),
                        mock.patch.object(window, "_start_media_import") as start,
                    ):
                        window._create_file_import_after_model(
                            Path(temp_dir) / "all-streams.mp4"
                        )

                    items = start.call_args.args[0]
                    self.assertEqual([2, 5], [item.audio_plan.stream_index for item in items])
                    self.assertEqual(
                        [None, None],
                        [item.audio_plan.channel_index for item in items],
                    )
                    self.assertEqual(2, len({item.dialog_id for item in items}))
                    self.assertEqual(2, len({item.relative_path for item in items}))
                    self.assertEqual(2, len(repository.list_dialogs()))
                    self.assertFalse(start.call_args.kwargs["single_dialog"])
                    self.assertEqual(
                        items[0].dialog_id,
                        start.call_args.kwargs["select_dialog_id"],
                    )
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_mp4_explicit_stereo_split_creates_left_and_right_dialogs(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.media_import import AudioStreamInfo
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(
                    repository=repository,
                    audio_backend=FakeAudioBackend(),
                )
                stereo = AudioStreamInfo(
                    stream_index=3,
                    audio_ordinal=0,
                    codec_name="aac",
                    channels=2,
                    channel_layout="stereo",
                    title="Interview",
                    is_default=True,
                )
                split_choice = (
                    f"Только {stereo.display_label} · L/R в отдельные диалоги"
                )
                try:
                    with (
                        mock.patch(
                            "pretty_listener.ui.probe_media_audio_streams",
                            return_value=[stereo],
                        ),
                        mock.patch.object(
                            window,
                            "_get_item",
                            return_value=(split_choice, True),
                        ),
                        mock.patch.object(window, "_start_media_import") as start,
                    ):
                        window._create_file_import_after_model(
                            Path(temp_dir) / "stereo.mp4"
                        )

                    items = start.call_args.args[0]
                    self.assertEqual([0, 1], [item.audio_plan.channel_index for item in items])
                    self.assertEqual(
                        ["independent_stereo", "independent_stereo"],
                        [item.audio_plan.reason for item in items],
                    )
                    self.assertTrue(items[0].audio_plan.label.endswith(" · L"))
                    self.assertTrue(items[1].audio_plan.label.endswith(" · R"))
                    self.assertEqual(2, len({item.dialog_id for item in items}))
                    self.assertEqual(2, len(repository.list_dialogs()))
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_mp4_folder_import_uses_only_each_files_primary_stream(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.media_import import AudioStreamInfo
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(
                    repository=repository,
                    audio_backend=FakeAudioBackend(),
                )
                root = Path(temp_dir) / "folder"
                first = root / "first.mp4"
                second = root / "second.mp4"
                streams_by_path = {
                    first: [
                        AudioStreamInfo(2, 0, "aac", 1, "mono", title="Alt"),
                        AudioStreamInfo(
                            4,
                            1,
                            "aac",
                            1,
                            "mono",
                            title="Primary",
                            is_default=True,
                        ),
                    ],
                    second: [
                        AudioStreamInfo(
                            6,
                            0,
                            "opus",
                            1,
                            "mono",
                            title="Primary",
                            is_default=True,
                        ),
                        AudioStreamInfo(8, 1, "opus", 1, "mono", title="Alt"),
                    ],
                }

                def probe(path: Path):
                    return streams_by_path[path]

                try:
                    with (
                        mock.patch(
                            "pretty_listener.ui.probe_media_audio_streams",
                            side_effect=probe,
                        ) as probe_mock,
                        mock.patch.object(window, "_get_item") as prompt,
                        mock.patch.object(window, "_start_media_import") as start,
                    ):
                        window._create_folder_import_after_model(
                            root,
                            [first, second],
                            "Каждый файл = отдельный диалог",
                            datetime(2026, 8, 10, 12, 0, 0),
                        )

                    prompt.assert_not_called()
                    self.assertEqual([mock.call(first), mock.call(second)], probe_mock.call_args_list)
                    items = start.call_args.args[0]
                    self.assertEqual([4, 6], [item.audio_plan.stream_index for item in items])
                    self.assertEqual(
                        [None, None],
                        [item.audio_plan.channel_index for item in items],
                    )
                    self.assertEqual(2, len(items))
                    self.assertEqual(2, len({item.dialog_id for item in items}))
                    self.assertEqual(2, len(repository.list_dialogs()))
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_media_worker_limit_tracks_selected_model(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.settings import DEVICE_CPU, TranscriptionSettings
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with (
                mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}),
                mock.patch(
                    "pretty_listener.ui.transcription_worker_count",
                    side_effect=lambda model_size=None, runtime=None, user_limit=None: 1
                    if model_size == "medium"
                    else 3,
                ),
            ):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                # This test exercises only worker-limit recalculation. Keep the
                # asynchronous startup auth restore from turning the direct
                # settings call below into a modal "busy" notification.
                with mock.patch.object(
                    MainWindow,
                    "_restore_cloud_session",
                    return_value=None,
                ):
                    window = MainWindow(
                        repository=repository,
                        audio_backend=FakeAudioBackend(),
                    )
                try:
                    self.assertEqual(3, window._media_import_max_inflight_turns)
                    window.model_combo.setCurrentText("medium")
                    app.processEvents()
                    self.assertEqual(1, window._media_import_max_inflight_turns)
                    window._apply_transcription_settings(
                        TranscriptionSettings(
                            model_size="base",
                            device_mode=DEVICE_CPU,
                            worker_limit=2,
                        )
                    )
                    self.assertEqual("base", window.model_combo.currentText())
                    self.assertIn("base · CPU", window.settings_summary_label.text())
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_media_adaptive_workers_ramp_after_successful_turns(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.models import SpeakerTurn, TranscriptionResult
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow, MediaImportQueueItem, MediaTurnQueueItem

        class FakeTranscription:
            def __init__(self) -> None:
                self.submitted: list[int] = []

            def submit_turn(self, turn, **kwargs):  # type: ignore[no-untyped-def]
                self.submitted.append(kwargs["turn_index"])
                return concurrent.futures.Future()

            def drain_events(self):  # type: ignore[no-untyped-def]
                return []

            def stop(self, wait: bool = True) -> None:
                pass

            def start(self) -> None:
                pass

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    fake_transcription = FakeTranscription()
                    window.transcription = fake_transcription  # type: ignore[assignment]
                    window._importing_media = True
                    window._media_import_max_inflight_turns = 3
                    window._media_import_adaptive_limit = 1
                    window._media_import_last_stable_worker_limit = 1
                    window._media_current_turn_total = 3
                    item = MediaImportQueueItem(
                        media_path=Path("sample.wav"),
                        relative_path=Path("sample.wav"),
                        dialog_id=1,
                        job_id="job",
                    )
                    turn = SpeakerTurn(
                        source="remote",
                        started_at=0.0,
                        ended_at=1.0,
                        sample_rate=16_000,
                        pcm_bytes=b"\0" * 32_000,
                    )
                    window._media_turn_queue = [
                        MediaTurnQueueItem(item, turn, index, 3, 1)
                        for index in (1, 2, 3)
                    ]

                    window._submit_media_turns()
                    self.assertEqual([1], fake_transcription.submitted)
                    self.assertEqual(1, window._media_import_adaptive_limit)

                    window._on_media_turn_ready(
                        (
                            ("job", 1),
                            TranscriptionResult(
                                source="remote",
                                started_at=0.0,
                                ended_at=1.0,
                                recognized_at=2.0,
                                language=None,
                                language_probability=None,
                                text="",
                            ),
                        )
                    )

                    self.assertEqual(2, window._media_import_adaptive_limit)
                    self.assertEqual([1, 2, 3], fake_transcription.submitted)
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_community_persistence_failure_stops_before_stt_and_finalize(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.community_diarization import COMMUNITY_BACKEND
        from pretty_listener.media_import import MediaFileAnalysis
        from pretty_listener.models import ProcessingProgress, SpeakerActivity, SpeakerTurn
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow, MediaImportQueueItem

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    dialog_id = repository.create_dialog("Community fail closed").id
                    job_id = "community-persist-failure"
                    item = MediaImportQueueItem(
                        media_path=Path("sample.wav"),
                        relative_path=Path("sample.wav"),
                        dialog_id=dialog_id,
                        duration_seconds=1.0,
                        job_id=job_id,
                    )
                    queued_item = MediaImportQueueItem(
                        media_path=Path("queued.wav"),
                        relative_path=Path("queued.wav"),
                        dialog_id=dialog_id,
                        duration_seconds=1.0,
                        job_id="queued-job",
                    )
                    temporary_audio = Path(temp_dir) / "analysis.wav"
                    temporary_audio.write_bytes(b"temporary audio")
                    turn = SpeakerTurn(
                        source="remote",
                        started_at=0.0,
                        ended_at=1.0,
                        sample_rate=16_000,
                        pcm_bytes=b"",
                        local_cluster_id=1,
                        diarization_backend=COMMUNITY_BACKEND,
                        diarization_model_revision="test-revision",
                    )
                    activity = SpeakerActivity(
                        started_at=0.0,
                        ended_at=1.0,
                        local_cluster_id=1,
                        is_exclusive=True,
                        backend=COMMUNITY_BACKEND,
                        model_revision="test-revision",
                    )
                    analysis = MediaFileAnalysis(
                        media_path=str(item.media_path),
                        relative_path=item.relative_path.as_posix(),
                        duration_seconds=1.0,
                        turns=[turn],
                        warnings=[],
                        job_id=job_id,
                        temporary_audio_path=str(temporary_audio),
                        speaker_activities=[activity],
                        diarization_backend=COMMUNITY_BACKEND,
                        diarization_model_revision="test-revision",
                    )
                    window._importing_media = True
                    window._listening = False
                    window._media_import_total = 2
                    window._media_import_current_item = item
                    window._media_import_queue = [queued_item]
                    window._media_import_item_by_job[job_id] = item
                    window._job_dialog_ids[job_id] = dialog_id
                    window._job_speaker_assignments[job_id] = {1: None}
                    window._job_provisional_speaker_clusters[job_id] = {1}
                    window._processing_jobs[job_id] = ProcessingProgress(
                        job_id=job_id,
                        kind="media_import",
                        stage="speech_scan",
                        completed_units=1,
                        total_units=1,
                        percent=100,
                        label="sample.wav",
                        detail=None,
                        updated_at=0.0,
                    )
                    old_media_import = window.media_import
                    old_transcription = window.transcription

                    with (
                        mock.patch.object(window, "_drain_processing_events"),
                        mock.patch.object(
                            window,
                            "_coalesce_speaker_turns",
                            return_value=[turn],
                        ),
                        mock.patch.object(
                            repository,
                            "record_media_diarization",
                            side_effect=RuntimeError("database full"),
                        ) as persist,
                        mock.patch.object(
                            repository,
                            "finalize_dialog_speakers",
                        ) as finalize,
                        mock.patch.object(window, "_submit_media_turns") as submit_stt,
                        mock.patch.object(
                            window,
                            "_complete_current_media_file",
                        ) as complete_file,
                        mock.patch.object(window, "_stop_worker_service") as stop_service,
                        mock.patch.object(
                            window,
                            "_new_media_import_service",
                            return_value=old_media_import,
                        ),
                        mock.patch.object(
                            window,
                            "_new_transcription_service",
                            return_value=old_transcription,
                        ),
                        mock.patch.object(window, "_load_dialogs"),
                        mock.patch.object(window, "_load_speakers"),
                        mock.patch.object(window, "_show_warning") as show_warning,
                        mock.patch.object(
                            window,
                            "_finish_media_import",
                            wraps=window._finish_media_import,
                        ) as finish_import,
                    ):
                        window._on_media_analysis_ready((item, analysis))

                        persist.assert_called_once_with(
                            dialog_id=dialog_id,
                            job_id=job_id,
                            media_path=str(item.media_path),
                            relative_path=item.relative_path.as_posix(),
                            duration_seconds=1.0,
                            backend=COMMUNITY_BACKEND,
                            model_revision="test-revision",
                            activities=[activity],
                            assignments={1: None},
                        )
                        finish_import.assert_called_once_with(stopped=True)
                        submit_stt.assert_not_called()
                        complete_file.assert_not_called()
                        finalize.assert_not_called()
                        stop_service.assert_any_call(old_media_import, force=True)
                        stop_service.assert_any_call(old_transcription, force=True)
                        show_warning.assert_called_once()
                        self.assertIn("database full", show_warning.call_args.args[0])

                    self.assertFalse(temporary_audio.exists())
                    self.assertFalse(window._importing_media)
                    self.assertFalse(window._import_stop_requested)
                    self.assertIsNone(window._media_import_current_item)
                    self.assertEqual([], window._media_import_queue)
                    self.assertNotIn(job_id, window._processing_jobs)
                    self.assertNotIn(job_id, window._job_dialog_ids)
                    self.assertNotIn(job_id, window._job_speaker_assignments)
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_media_memory_failure_rolls_back_and_requeues_active_turns(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.models import SpeakerTurn
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow, MediaImportQueueItem, MediaTurnQueueItem

        class FakeTranscription:
            def __init__(self) -> None:
                self.submitted: list[int] = []
                self.started = 0
                self.stopped = 0

            def submit_turn(self, turn, **kwargs):  # type: ignore[no-untyped-def]
                self.submitted.append(kwargs["turn_index"])
                return concurrent.futures.Future()

            def drain_events(self):  # type: ignore[no-untyped-def]
                return []

            def stop(self, wait: bool = True) -> None:
                self.stopped += 1

            def start(self) -> None:
                self.started += 1

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    replacement = FakeTranscription()
                    window.transcription = FakeTranscription()  # type: ignore[assignment]
                    window._new_transcription_service = lambda model: replacement  # type: ignore[method-assign]
                    window._importing_media = True
                    window._media_import_max_inflight_turns = 3
                    window._media_import_adaptive_limit = 3
                    window._media_import_last_stable_worker_limit = 2
                    window._media_current_turn_total = 3
                    item = MediaImportQueueItem(
                        media_path=Path("sample.wav"),
                        relative_path=Path("sample.wav"),
                        dialog_id=1,
                        job_id="job",
                    )
                    turn = SpeakerTurn(
                        source="remote",
                        started_at=0.0,
                        ended_at=1.0,
                        sample_rate=16_000,
                        pcm_bytes=b"\0" * 32_000,
                    )
                    active_one = MediaTurnQueueItem(item, turn, 1, 3, 1)
                    active_two = MediaTurnQueueItem(item, turn, 2, 3, 1)
                    queued_three = MediaTurnQueueItem(item, turn, 3, 3, 1)
                    window._media_active_turns = {
                        ("job", 1): active_one,
                        ("job", 2): active_two,
                    }
                    window._media_turn_queue = [queued_three]

                    window._on_media_turn_failed((("job", 1), "killed", True))

                    self.assertEqual(2, window._media_import_adaptive_limit)
                    self.assertEqual(2, window._media_import_max_inflight_turns)
                    self.assertEqual(0, window._media_current_turn_done)
                    self.assertEqual([1, 2], replacement.submitted)
                    self.assertEqual([3], [item.turn_index for item in window._media_turn_queue])
                    self.assertEqual(1, replacement.started)
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_media_oom_counts_active_turn_already_inserted_from_event_queue(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.models import SpeakerTurn, TranscriptionResult
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow, MediaImportQueueItem, MediaTurnQueueItem

        class FakeTranscription:
            def __init__(self) -> None:
                self.submitted: list[int] = []

            def submit_turn(self, turn, **kwargs):  # type: ignore[no-untyped-def]
                self.submitted.append(kwargs["turn_index"])
                return concurrent.futures.Future()

            def drain_events(self):  # type: ignore[no-untyped-def]
                return []

            def stop(self, wait: bool = True) -> None:
                pass

            def start(self) -> None:
                pass

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    replacement = FakeTranscription()
                    window._new_transcription_service = lambda model: replacement  # type: ignore[method-assign]
                    window._importing_media = True
                    window._media_import_max_inflight_turns = 2
                    window._media_import_adaptive_limit = 2
                    window._media_import_last_stable_worker_limit = 1
                    window._media_current_turn_total = 2
                    item = MediaImportQueueItem(
                        media_path=Path("sample.wav"),
                        relative_path=Path("sample.wav"),
                        dialog_id=1,
                        job_id="event-race-job",
                    )
                    turn = SpeakerTurn(
                        source="remote",
                        started_at=0.0,
                        ended_at=1.0,
                        sample_rate=16_000,
                        pcm_bytes=b"\0" * 32_000,
                    )
                    failed = MediaTurnQueueItem(item, turn, 1, 2, 1)
                    already_inserted = MediaTurnQueueItem(item, turn, 2, 2, 1)
                    window._media_active_turns = {
                        ("event-race-job", 1): failed,
                        ("event-race-job", 2): already_inserted,
                    }
                    window._inserted_turn_keys.add(("event-race-job", 2))
                    window._handle_transcribed_turn = mock.Mock()  # type: ignore[method-assign]
                    window._complete_current_media_file = mock.Mock()  # type: ignore[method-assign]

                    window._on_media_turn_failed(
                        (("event-race-job", 1), "killed", True)
                    )

                    telemetry = window._media_telemetry_by_job["event-race-job"]
                    self.assertEqual(1, window._media_current_turn_done)
                    self.assertEqual(1, telemetry.completed_turns)
                    self.assertEqual([1], replacement.submitted)
                    self.assertNotIn(2, replacement.submitted)

                    window._on_media_turn_ready(
                        (
                            ("event-race-job", 1),
                            TranscriptionResult(
                                source="remote",
                                started_at=0.0,
                                ended_at=1.0,
                                recognized_at=3.0,
                                language="en",
                                language_probability=1.0,
                                text="retry",
                            ),
                        )
                    )

                    self.assertEqual(2, window._media_current_turn_done)
                    window._complete_current_media_file.assert_called_once_with()
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_attributed_media_dispatches_whole_file_and_handles_result_list(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.models import SpeakerTurn, TranscriptionResult
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow, MediaImportQueueItem, MediaTurnQueueItem

        class FakeTranscription:
            def __init__(self) -> None:
                self.attributed_turns: list[SpeakerTurn] = []
                self.kwargs: dict[str, object] = {}

            def submit_attributed_media(self, turns, **kwargs):  # type: ignore[no-untyped-def]
                self.attributed_turns = list(turns)
                self.kwargs = dict(kwargs)
                return concurrent.futures.Future()

            def submit_turn(self, turn, **kwargs):  # type: ignore[no-untyped-def]
                raise AssertionError("whole-file item must not use submit_turn")

            def drain_events(self):  # type: ignore[no-untyped-def]
                return []

            def stop(self, wait: bool = True) -> None:
                pass

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    fake_transcription = FakeTranscription()
                    window.transcription = fake_transcription  # type: ignore[assignment]
                    window._importing_media = True
                    window._media_import_adaptive_limit = 1
                    window._media_current_turn_total = 1
                    item = MediaImportQueueItem(
                        media_path=Path("sample.wav"),
                        relative_path=Path("sample.wav"),
                        dialog_id=7,
                        job_id="whole-job",
                    )
                    first_turn = SpeakerTurn(
                        source="remote",
                        started_at=0.0,
                        ended_at=1.0,
                        sample_rate=16_000,
                        pcm_bytes=b"\0" * 32_000,
                        local_cluster_id=1,
                    )
                    second_turn = SpeakerTurn(
                        source="remote",
                        started_at=1.0,
                        ended_at=2.0,
                        sample_rate=16_000,
                        pcm_bytes=b"\0" * 32_000,
                        local_cluster_id=2,
                    )
                    queue_item = MediaTurnQueueItem(
                        media_item=item,
                        turn=first_turn,
                        turn_index=1,
                        total_turns=1,
                        file_index=3,
                        mode="attributed_file",
                        attribution_turns=(first_turn, second_turn),
                    )
                    window._media_turn_queue = [queue_item]
                    window._handle_transcribed_turn = mock.Mock()  # type: ignore[method-assign]
                    window._complete_current_media_file = mock.Mock()  # type: ignore[method-assign]

                    window._submit_media_turns()

                    self.assertEqual([first_turn, second_turn], fake_transcription.attributed_turns)
                    self.assertEqual("whole-job", fake_transcription.kwargs["job_id"])
                    self.assertIn(("whole-job", 1), window._media_active_turns)

                    results = [
                        TranscriptionResult(
                            source="remote",
                            started_at=0.0,
                            ended_at=0.9,
                            recognized_at=3.0,
                            language="en",
                            language_probability=0.9,
                            text="first",
                            local_cluster_id=1,
                        ),
                        TranscriptionResult(
                            source="remote",
                            started_at=1.1,
                            ended_at=1.9,
                            recognized_at=3.0,
                            language="en",
                            language_probability=0.9,
                            text="second",
                            local_cluster_id=2,
                        ),
                    ]
                    window._on_media_turn_ready((("whole-job", 1), results))

                    handled = [
                        call.args[0]
                        for call in window._handle_transcribed_turn.call_args_list
                    ]
                    self.assertEqual(results, [event.result for event in handled])
                    self.assertEqual([1, 2], [event.turn_index for event in handled])
                    self.assertEqual([2, 2], [event.total_turns for event in handled])
                    self.assertEqual(2, window._media_telemetry_by_job["whole-job"].completed_turns)
                    self.assertNotIn(("whole-job", 1), window._media_active_turns)
                    window._complete_current_media_file.assert_called_once_with()
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_parakeet_long_media_queues_one_attributed_chunk_job(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.media_import import MediaFileAnalysis
        from pretty_listener.models import SpeakerTurn
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow, MediaImportQueueItem

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    item = MediaImportQueueItem(
                        media_path=Path("long.wav"),
                        relative_path=Path("long.wav"),
                        dialog_id=7,
                        job_id="long-job",
                    )
                    turn = SpeakerTurn(
                        source="remote",
                        started_at=0.0,
                        ended_at=301.0,
                        sample_rate=16_000,
                        pcm_bytes=b"",
                        local_cluster_id=1,
                        audio_path="long.wav",
                        audio_start_seconds=0.0,
                        audio_end_seconds=301.0,
                    )
                    analysis = MediaFileAnalysis(
                        media_path="long.wav",
                        relative_path="long.wav",
                        duration_seconds=301.0,
                        turns=[turn],
                        warnings=[],
                        job_id="long-job",
                    )
                    window._importing_media = True
                    window._media_import_current_item = item
                    window._media_import_item_by_job["long-job"] = item
                    window._job_dialog_ids["long-job"] = 7
                    self.assertEqual("parakeet", window.model_combo.currentText())

                    with (
                        mock.patch(
                            "pretty_listener.ui.ATTRIBUTED_CHUNKS_ENABLED",
                            False,
                        ),
                        mock.patch.object(
                            window,
                            "_coalesce_speaker_turns",
                            return_value=[turn],
                        ),
                        mock.patch.object(repository, "record_media_diarization"),
                        mock.patch.object(window, "_submit_media_turns") as submit,
                    ):
                        window._on_media_analysis_ready((item, analysis))

                    self.assertEqual(1, window._media_current_turn_total)
                    self.assertEqual(1, len(window._media_turn_queue))
                    queued = window._media_turn_queue[0]
                    self.assertEqual("attributed_chunks", queued.mode)
                    self.assertEqual((turn,), queued.attribution_turns)
                    self.assertFalse(window._media_import_warnings)
                    submit.assert_called_once_with()
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_attributed_chunks_dispatches_service_defaults_and_handles_results(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.models import SpeakerTurn, TranscriptionResult
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow, MediaImportQueueItem, MediaTurnQueueItem

        class FakeTranscription:
            def __init__(self) -> None:
                self.attributed_turns: list[SpeakerTurn] = []
                self.kwargs: dict[str, object] = {}

            def submit_attributed_chunks(self, turns, **kwargs):  # type: ignore[no-untyped-def]
                self.attributed_turns = list(turns)
                self.kwargs = dict(kwargs)
                return concurrent.futures.Future()

            def submit_turn(self, turn, **kwargs):  # type: ignore[no-untyped-def]
                raise AssertionError("chunk item must not use submit_turn")

            def drain_events(self):  # type: ignore[no-untyped-def]
                return []

            def stop(self, wait: bool = True) -> None:
                pass

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    fake_transcription = FakeTranscription()
                    window.transcription = fake_transcription  # type: ignore[assignment]
                    window._importing_media = True
                    window._media_import_adaptive_limit = 1
                    window._media_current_duration_seconds = 601.0
                    window._media_current_turn_total = 1
                    item = MediaImportQueueItem(
                        media_path=Path("long.wav"),
                        relative_path=Path("long.wav"),
                        dialog_id=7,
                        job_id="chunk-job",
                    )
                    turn = SpeakerTurn(
                        source="remote",
                        started_at=0.0,
                        ended_at=1.0,
                        sample_rate=16_000,
                        pcm_bytes=b"",
                        local_cluster_id=1,
                    )
                    queue_item = MediaTurnQueueItem(
                        media_item=item,
                        turn=turn,
                        turn_index=1,
                        total_turns=1,
                        file_index=2,
                        mode="attributed_chunks",
                        attribution_turns=(turn,),
                    )
                    window._media_turn_queue = [queue_item]
                    window._handle_transcribed_turn = mock.Mock()  # type: ignore[method-assign]
                    window._complete_current_media_file = mock.Mock()  # type: ignore[method-assign]

                    window._submit_media_turns()

                    self.assertEqual([turn], fake_transcription.attributed_turns)
                    self.assertNotIn("core_seconds", fake_transcription.kwargs)
                    self.assertNotIn("context_seconds", fake_transcription.kwargs)
                    self.assertEqual(601.0, fake_transcription.kwargs["duration_seconds"])
                    result = TranscriptionResult(
                        source="remote",
                        started_at=0.0,
                        ended_at=1.0,
                        recognized_at=3.0,
                        language="en",
                        language_probability=1.0,
                        text="complete",
                        local_cluster_id=1,
                    )
                    window._on_media_turn_ready((("chunk-job", 1), [result]))

                    handled = window._handle_transcribed_turn.call_args.args[0]
                    self.assertEqual(result, handled.result)
                    window._complete_current_media_file.assert_called_once_with()
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_legacy_media_results_keep_original_turn_indexes(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.models import SpeakerTurn, TranscriptionResult
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow, MediaImportQueueItem, MediaTurnQueueItem

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    window._importing_media = True
                    window._media_current_turn_total = 2
                    item = MediaImportQueueItem(
                        media_path=Path("sample.wav"),
                        relative_path=Path("sample.wav"),
                        dialog_id=17,
                        job_id="legacy-job",
                    )
                    turn = SpeakerTurn(
                        source="remote",
                        started_at=0.0,
                        ended_at=1.0,
                        sample_rate=16_000,
                        pcm_bytes=b"\0" * 32_000,
                    )
                    window._handle_transcribed_turn = mock.Mock()  # type: ignore[method-assign]
                    window._submit_media_turns = mock.Mock()  # type: ignore[method-assign]
                    window._complete_current_media_file = mock.Mock()  # type: ignore[method-assign]

                    for index in (1, 2):
                        queue_item = MediaTurnQueueItem(
                            media_item=item,
                            turn=turn,
                            turn_index=index,
                            total_turns=2,
                            file_index=1,
                        )
                        window._media_active_turns[("legacy-job", index)] = queue_item
                        window._on_media_turn_ready(
                            (
                                ("legacy-job", index),
                                TranscriptionResult(
                                    source="remote",
                                    started_at=float(index - 1),
                                    ended_at=float(index),
                                    recognized_at=3.0,
                                    language="en",
                                    language_probability=1.0,
                                    text=f"turn {index}",
                                ),
                            )
                        )

                    handled = [
                        call.args[0]
                        for call in window._handle_transcribed_turn.call_args_list
                    ]
                    self.assertEqual([1, 2], [event.turn_index for event in handled])
                    self.assertEqual([2, 2], [event.total_turns for event in handled])
                    window._complete_current_media_file.assert_called_once_with()
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_attributed_media_oom_falls_back_to_legacy_turn_queue(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.models import SpeakerTurn, TranscriptionResult
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow, MediaImportQueueItem, MediaTurnQueueItem

        class FakeTranscription:
            def __init__(self) -> None:
                self.started = 0
                self.submitted: list[int] = []

            def submit_turn(self, turn, **kwargs):  # type: ignore[no-untyped-def]
                self.submitted.append(kwargs["turn_index"])
                return concurrent.futures.Future()

            def submit_attributed_media(self, turns, **kwargs):  # type: ignore[no-untyped-def]
                raise AssertionError("fallback must use per-turn transcription")

            def drain_events(self):  # type: ignore[no-untyped-def]
                return []

            def start(self) -> None:
                self.started += 1

            def stop(self, wait: bool = True) -> None:
                pass

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    replacement = FakeTranscription()
                    window._new_transcription_service = lambda model: replacement  # type: ignore[method-assign]
                    window._importing_media = True
                    window._media_import_adaptive_limit = 1
                    window._media_import_max_inflight_turns = 1
                    window._media_import_last_stable_worker_limit = 1
                    window._media_current_turn_total = 1
                    item = MediaImportQueueItem(
                        media_path=Path("sample.wav"),
                        relative_path=Path("sample.wav"),
                        dialog_id=11,
                        job_id="oom-job",
                    )
                    turns = tuple(
                        SpeakerTurn(
                            source="remote",
                            started_at=float(index - 1),
                            ended_at=float(index),
                            sample_rate=16_000,
                            pcm_bytes=b"\0" * 32_000,
                            local_cluster_id=index,
                        )
                        for index in (1, 2)
                    )
                    attributed_item = MediaTurnQueueItem(
                        media_item=item,
                        turn=turns[0],
                        turn_index=1,
                        total_turns=1,
                        file_index=1,
                        mode="attributed_file",
                        attribution_turns=turns,
                    )
                    window._media_active_turns = {("oom-job", 1): attributed_item}
                    window._media_turn_submission_generation[("oom-job", 1)] = 1

                    window._on_media_turn_failed(
                        (("oom-job", 1), 1, "killed", True)
                    )

                    self.assertTrue(window._importing_media)
                    self.assertFalse(window._import_stop_requested)
                    self.assertEqual(1, replacement.started)
                    self.assertEqual([1], replacement.submitted)
                    self.assertEqual(2, window._media_current_turn_total)
                    self.assertEqual(0, window._media_current_turn_done)
                    self.assertEqual(
                        ["turn"],
                        [queued.mode for queued in window._media_turn_queue],
                    )
                    self.assertEqual(
                        [2],
                        [queued.turn_index for queued in window._media_turn_queue],
                    )
                    self.assertEqual("turn", window._media_active_turns[("oom-job", 1)].mode)
                    self.assertEqual(
                        2,
                        window._media_turn_submission_generation[("oom-job", 1)],
                    )

                    window._handle_transcribed_turn = mock.Mock()  # type: ignore[method-assign]
                    stale_result = TranscriptionResult(
                        source="remote",
                        started_at=0.0,
                        ended_at=1.0,
                        recognized_at=3.0,
                        language="en",
                        language_probability=1.0,
                        text="stale",
                    )
                    window._on_media_turn_ready(
                        (("oom-job", 1), 1, stale_result)
                    )
                    self.assertIn(("oom-job", 1), window._media_active_turns)
                    window._handle_transcribed_turn.assert_not_called()
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_attributed_chunk_error_falls_back_without_partial_results(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.models import SpeakerTurn, TranscriptionResult
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow, MediaImportQueueItem, MediaTurnQueueItem

        class FakeTranscription:
            def __init__(self) -> None:
                self.submitted: list[int] = []

            def submit_turn(self, turn, **kwargs):  # type: ignore[no-untyped-def]
                self.submitted.append(kwargs["turn_index"])
                return concurrent.futures.Future()

            def drain_events(self):  # type: ignore[no-untyped-def]
                return []

            def stop(self, wait: bool = True) -> None:
                pass

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    fake_transcription = FakeTranscription()
                    window.transcription = fake_transcription  # type: ignore[assignment]
                    window._importing_media = True
                    window._media_import_adaptive_limit = 1
                    window._media_import_max_inflight_turns = 1
                    window._media_current_turn_total = 1
                    item = MediaImportQueueItem(
                        media_path=Path("long.wav"),
                        relative_path=Path("long.wav"),
                        dialog_id=11,
                        job_id="chunk-fallback-job",
                    )
                    turns = tuple(
                        SpeakerTurn(
                            source="remote",
                            started_at=float(index - 1),
                            ended_at=float(index),
                            sample_rate=16_000,
                            pcm_bytes=b"",
                            local_cluster_id=index,
                        )
                        for index in (1, 2)
                    )
                    chunk_item = MediaTurnQueueItem(
                        media_item=item,
                        turn=turns[0],
                        turn_index=1,
                        total_turns=1,
                        file_index=1,
                        mode="attributed_chunks",
                        attribution_turns=turns,
                    )
                    window._media_active_turns = {
                        ("chunk-fallback-job", 1): chunk_item
                    }
                    window._media_turn_submission_generation[
                        ("chunk-fallback-job", 1)
                    ] = 1
                    window._handle_transcribed_turn = mock.Mock()  # type: ignore[method-assign]

                    window._on_media_turn_failed(
                        (
                            ("chunk-fallback-job", 1),
                            1,
                            "word timestamps unavailable",
                            False,
                        )
                    )

                    self.assertEqual([1], fake_transcription.submitted)
                    self.assertEqual(2, window._media_current_turn_total)
                    self.assertEqual(0, window._media_current_turn_done)
                    self.assertEqual(
                        "turn",
                        window._media_active_turns[("chunk-fallback-job", 1)].mode,
                    )
                    self.assertEqual(
                        [2],
                        [queued.turn_index for queued in window._media_turn_queue],
                    )
                    self.assertIn(
                        "word timestamps unavailable",
                        "\n".join(window._media_import_warnings),
                    )
                    window._handle_transcribed_turn.assert_not_called()

                    stale = TranscriptionResult(
                        source="remote",
                        started_at=0.0,
                        ended_at=1.0,
                        recognized_at=3.0,
                        language="en",
                        language_probability=1.0,
                        text="partial chunk result",
                    )
                    window._on_media_turn_ready(
                        (("chunk-fallback-job", 1), 1, [stale])
                    )
                    window._handle_transcribed_turn.assert_not_called()
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_stop_active_attributed_chunks_cancels_between_windows_then_cleans_up(
        self,
    ) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.models import SpeakerTurn
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow, MediaImportQueueItem, MediaTurnQueueItem

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    window._importing_media = True
                    window._listening = False
                    item = MediaImportQueueItem(
                        media_path=Path("long.wav"),
                        relative_path=Path("long.wav"),
                        dialog_id=13,
                        job_id="stop-chunk-job",
                    )
                    turn = SpeakerTurn(
                        source="remote",
                        started_at=0.0,
                        ended_at=301.0,
                        sample_rate=16_000,
                        pcm_bytes=b"",
                    )
                    chunk_item = MediaTurnQueueItem(
                        media_item=item,
                        turn=turn,
                        turn_index=1,
                        total_turns=1,
                        file_index=1,
                        mode="attributed_chunks",
                        attribution_turns=(turn,),
                    )
                    window._media_import_current_item = item
                    window._media_current_turn_total = 1
                    window._media_active_turns = {("stop-chunk-job", 1): chunk_item}
                    window._media_turn_submission_generation = {
                        ("stop-chunk-job", 1): 1
                    }
                    old_media_import = window.media_import
                    old_transcription = window.transcription

                    with (
                        mock.patch.object(
                            old_transcription,
                            "cancel_attributed_chunks",
                            return_value=True,
                        ) as cancel_chunks,
                        mock.patch.object(window, "_stop_worker_service") as stop_service,
                        mock.patch.object(window, "_cleanup_current_media_audio"),
                        mock.patch.object(
                            window,
                            "_new_media_import_service",
                            return_value=old_media_import,
                        ),
                        mock.patch.object(
                            window,
                            "_new_transcription_service",
                            return_value=old_transcription,
                        ),
                        mock.patch.object(
                            window,
                            "_finish_media_import",
                            wraps=window._finish_media_import,
                        ) as finish_import,
                    ):
                        window._request_stop_media_import()

                        cancel_chunks.assert_called_once_with("stop-chunk-job")
                        finish_import.assert_not_called()
                        stop_service.assert_not_called()
                        self.assertTrue(window._importing_media)

                        window._on_media_turn_failed(
                            (
                                ("stop-chunk-job", 1),
                                1,
                                "cancelled after window",
                                False,
                                True,
                            )
                        )

                    finish_import.assert_called_once_with(stopped=True)
                    stop_service.assert_any_call(old_media_import, force=True)
                    stop_service.assert_any_call(old_transcription, force=True)
                    self.assertFalse(window._importing_media)
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_stop_active_attributed_media_forces_immediate_cleanup(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.models import SpeakerTurn
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow, MediaImportQueueItem, MediaTurnQueueItem

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    window._importing_media = True
                    window._listening = False
                    item = MediaImportQueueItem(
                        media_path=Path("sample.wav"),
                        relative_path=Path("sample.wav"),
                        dialog_id=13,
                        job_id="stop-job",
                    )
                    turn = SpeakerTurn(
                        source="remote",
                        started_at=0.0,
                        ended_at=1.0,
                        sample_rate=16_000,
                        pcm_bytes=b"\0" * 32_000,
                    )
                    attributed_item = MediaTurnQueueItem(
                        media_item=item,
                        turn=turn,
                        turn_index=1,
                        total_turns=1,
                        file_index=1,
                        mode="attributed_file",
                        attribution_turns=(turn,),
                    )
                    window._media_import_current_item = item
                    window._media_current_turn_total = 1
                    window._media_active_turns = {("stop-job", 1): attributed_item}
                    old_media_import = window.media_import
                    old_transcription = window.transcription

                    with (
                        mock.patch.object(window, "_stop_worker_service") as stop_service,
                        mock.patch.object(window, "_cleanup_current_media_audio") as cleanup,
                        mock.patch.object(
                            window,
                            "_new_media_import_service",
                            return_value=old_media_import,
                        ),
                        mock.patch.object(
                            window,
                            "_new_transcription_service",
                            return_value=old_transcription,
                        ),
                        mock.patch.object(
                            window,
                            "_finish_media_import",
                            wraps=window._finish_media_import,
                        ) as finish_import,
                    ):
                        window._request_stop_media_import()

                        finish_import.assert_called_once_with(stopped=True)
                        stop_service.assert_any_call(old_media_import, force=True)
                        stop_service.assert_any_call(old_transcription, force=True)
                        cleanup.assert_called_once_with()

                    self.assertFalse(window._importing_media)
                    self.assertEqual({}, window._media_active_turns)
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_export_settings_restore_on_startup(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.settings import (
            ChatExportSettings,
            save_chat_export_settings,
            settings_path,
        )
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                save_chat_export_settings(
                    ChatExportSettings(export_format="pdf", time_format="ru"),
                    settings_path(),
                )
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                try:
                    self.assertEqual("pdf", window.chat_export_settings.export_format)
                    self.assertEqual(("pdf",), window.chat_export_settings.export_formats)
                    self.assertEqual("ru", window.chat_export_settings.time_format)
                    self.assertTrue(window.export_format_checkboxes["pdf"].isChecked())
                    self.assertFalse(window.export_format_checkboxes["txt"].isChecked())
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

    def test_account_button_is_immediately_before_settings_button(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                with mock.patch.object(
                    MainWindow,
                    "_restore_cloud_session",
                    return_value=None,
                ):
                    window = MainWindow(
                        repository=repository,
                        audio_backend=FakeAudioBackend(),
                    )
                try:
                    window.show()
                    app.processEvents()

                    self.assertEqual("accountButton", window.account_button.objectName())
                    self.assertEqual("settingsButton", window.settings_button.objectName())
                    self.assertIs(
                        window.account_button.parentWidget(),
                        window.settings_button.parentWidget(),
                    )
                    self.assertEqual(
                        window.account_button.geometry().top(),
                        window.settings_button.geometry().top(),
                    )
                    self.assertLess(
                        window.account_button.geometry().right(),
                        window.settings_button.geometry().left(),
                    )
                finally:
                    window.close()
        app.processEvents()

    def test_processing_location_defaults_local_and_cloud_requests_auth(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QComboBox, QDialogButtonBox

        from pretty_listener.settings import PROCESSING_CLOUD, PROCESSING_LOCAL
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                with mock.patch.object(
                    MainWindow,
                    "_restore_cloud_session",
                    return_value=None,
                ):
                    window = MainWindow(
                        repository=repository,
                        audio_backend=FakeAudioBackend(),
                    )
                auth_intent = mock.Mock()
                window._start_cloud_login = auth_intent  # type: ignore[method-assign]
                captured: dict[str, object] = {}

                def choose_cloud_and_apply() -> None:
                    active = app.activeModalWidget()
                    if active is None:
                        return
                    combo = active.findChild(QComboBox, "processingLocationCombo")
                    captured["values"] = [
                        combo.itemData(index) for index in range(combo.count())
                    ]
                    captured["default"] = combo.currentData()
                    combo.setCurrentIndex(combo.findData(PROCESSING_CLOUD))
                    for button_box in active.findChildren(QDialogButtonBox):
                        apply_button = button_box.button(QDialogButtonBox.Apply)
                        if apply_button is not None:
                            apply_button.click()
                            return

                try:
                    self.assertFalse(window._cloud_is_authenticated())
                    QTimer.singleShot(0, choose_cloud_and_apply)
                    window._open_settings_dialog()
                    app.processEvents()

                    self.assertEqual(
                        [PROCESSING_LOCAL, PROCESSING_CLOUD],
                        captured.get("values"),
                    )
                    self.assertEqual(PROCESSING_LOCAL, captured.get("default"))
                    self.assertEqual(PROCESSING_LOCAL, window.processing_settings.location)
                    self.assertTrue(window._pending_cloud_switch)
                    auth_intent.assert_called_once_with(prompt_switch=True)
                finally:
                    window.close()
        app.processEvents()

    def test_auth_completion_prompts_and_persists_cloud_processing(self) -> None:
        from pretty_listener.settings import (
            PROCESSING_CLOUD,
            ProcessingSettings,
        )
        from pretty_listener.ui import MainWindow

        confirm = mock.Mock(return_value=True)
        window = SimpleNamespace(
            _auth_in_progress=True,
            _pending_cloud_switch=False,
            auth_client=SimpleNamespace(is_authenticated=True),
            cloud_processing=SimpleNamespace(account_key=""),
            processing_settings=ProcessingSettings(),
            _cloud_is_authenticated=lambda: True,
            _update_account_button=mock.Mock(),
            _refresh_transport_state=mock.Mock(),
            _set_status=mock.Mock(),
            _load_cloud_profile=mock.Mock(),
            _confirm=confirm,
            _refresh_settings_summary=mock.Mock(),
            _show_info=mock.Mock(),
        )
        window._set_processing_location = lambda location: (  # type: ignore[attr-defined]
            MainWindow._set_processing_location(window, location)
        )
        session = SimpleNamespace(
            user=SimpleNamespace(subject="user-123"),
            storage_warning=None,
        )

        with mock.patch("pretty_listener.ui.save_processing_settings") as save:
            MainWindow._on_auth_completed(window, (session, True))

        confirm.assert_called_once()
        self.assertIn("облачную обработку", confirm.call_args.args[0])
        self.assertEqual(PROCESSING_CLOUD, window.processing_settings.location)
        self.assertEqual("user-123", window.cloud_processing.account_key)
        save.assert_called_once_with(ProcessingSettings(location=PROCESSING_CLOUD))

    def test_auth_transition_blocks_jobs_until_account_routing_is_committed(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from pretty_listener.settings import PROCESSING_CLOUD, PROCESSING_LOCAL
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        class BlockingAuthClient:
            def __init__(self) -> None:
                self.is_authenticated = False
                self.session = None
                self.login_started = threading.Event()
                self.login_release = threading.Event()
                self.logout_started = threading.Event()
                self.logout_release = threading.Event()

            def login(self):  # type: ignore[no-untyped-def]
                self.session = SimpleNamespace(
                    user=SimpleNamespace(subject="account-42"),
                    storage_warning=None,
                )
                self.is_authenticated = True
                # OidcAuthClient commits its token state in the worker before
                # the Future/Qt completion callback can commit account routing.
                self.login_started.set()
                if not self.login_release.wait(timeout=5):
                    raise TimeoutError("test login was not released")
                return self.session

            def logout(self) -> None:
                self.session = None
                self.is_authenticated = False
                self.logout_started.set()
                if not self.logout_release.wait(timeout=5):
                    raise TimeoutError("test logout was not released")

            def close(self) -> None:
                self.login_release.set()
                self.logout_release.set()

        def process_until(app, predicate) -> None:  # type: ignore[no-untyped-def]
            deadline = time.monotonic() + 5
            while not predicate() and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.01)
            self.assertTrue(predicate())

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                repository.create_dialog("Auth routing")
                with mock.patch.object(
                    MainWindow,
                    "_restore_cloud_session",
                    return_value=None,
                ):
                    window = MainWindow(
                        repository=repository,
                        audio_backend=FakeAudioBackend(),
                    )
                if window.auth_client is not None:
                    window.auth_client.close()
                if window.cloud_processing is not None:
                    window.cloud_processing.close()
                auth = BlockingAuthClient()
                cloud_processing = SimpleNamespace(account_key="default", close=mock.Mock())
                window.auth_client = auth  # type: ignore[assignment]
                window.cloud_api = None
                window.cloud_processing = cloud_processing  # type: ignore[assignment]
                window._confirm = mock.Mock(return_value=True)  # type: ignore[method-assign]
                try:
                    window._set_processing_location(PROCESSING_CLOUD)
                    window._refresh_transport_state()
                    self.assertTrue(window.start_button.isEnabled())
                    self.assertTrue(window.settings_button.isEnabled())

                    window._start_cloud_login(prompt_switch=True)
                    self.assertTrue(auth.login_started.wait(timeout=2))
                    self.assertTrue(window._is_busy())
                    self.assertFalse(window.start_button.isEnabled())
                    self.assertFalse(window.recognize_button.isEnabled())
                    self.assertFalse(window.settings_button.isEnabled())
                    self.assertEqual("default", cloud_processing.account_key)
                    self.assertTrue(window._cloud_is_authenticated())
                    self.assertFalse(window._cloud_processing_active())

                    auth.login_release.set()
                    process_until(app, lambda: not window._auth_in_progress)
                    self.assertEqual("account-42", cloud_processing.account_key)
                    self.assertEqual(PROCESSING_CLOUD, window.processing_settings.location)
                    self.assertTrue(window.start_button.isEnabled())

                    window._logout_cloud_account()
                    self.assertTrue(auth.logout_started.wait(timeout=2))
                    self.assertEqual(PROCESSING_LOCAL, window.processing_settings.location)
                    self.assertTrue(window._is_busy())
                    self.assertFalse(window.start_button.isEnabled())
                    self.assertFalse(window.settings_button.isEnabled())

                    auth.logout_release.set()
                    process_until(app, lambda: not window._auth_in_progress)
                    self.assertFalse(window._cloud_is_authenticated())
                    self.assertTrue(window.start_button.isEnabled())
                finally:
                    auth.login_release.set()
                    auth.logout_release.set()
                    window.close()
                    repository.close()
        app.processEvents()

    def test_account_popup_shows_profile_and_remaining_tokens(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QLabel

        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                with mock.patch.object(
                    MainWindow,
                    "_restore_cloud_session",
                    return_value=None,
                ):
                    window = MainWindow(
                        repository=repository,
                        audio_backend=FakeAudioBackend(),
                    )
                original_auth = window.auth_client
                if original_auth is not None:
                    original_auth.close()
                window.auth_client = SimpleNamespace(
                    is_authenticated=True,
                    session=SimpleNamespace(
                        user=SimpleNamespace(name="Session fallback", email="fallback@test")
                    ),
                    close=mock.Mock(),
                )
                window._cloud_profile = {
                    "claims": {
                        "name": "Alice Example",
                        "email": "alice@example.com",
                        "preferred_username": "alice",
                    },
                    "usage": {
                        "entitlement": "pro",
                        "tokens_remaining": 321,
                    },
                }
                captured: dict[str, object] = {}

                def inspect_and_close_popup() -> None:
                    active = app.activeModalWidget()
                    if active is None:
                        return
                    captured["object_name"] = active.objectName()
                    captured["labels"] = [
                        label.text() for label in active.findChildren(QLabel)
                    ]
                    active.reject()

                try:
                    window._update_account_button()
                    self.assertEqual("👤", window.account_button.text())
                    QTimer.singleShot(0, inspect_and_close_popup)
                    window._show_account_dialog()

                    self.assertEqual("accountDialog", captured.get("object_name"))
                    labels = captured.get("labels", [])
                    self.assertIn("Alice Example", labels)
                    self.assertIn("alice@example.com", labels)
                    self.assertIn("pro", labels)
                    self.assertIn("321", labels)
                    self.assertIn("Осталось токенов", labels)
                finally:
                    window.close()
        app.processEvents()

    def test_cloud_quota_failure_can_switch_processing_to_local(self) -> None:
        from pretty_listener.settings import PROCESSING_LOCAL
        from pretty_listener.ui import MainWindow

        confirm = mock.Mock(return_value=True)
        set_location = mock.Mock()
        set_status = mock.Mock()
        window = SimpleNamespace(
            _confirm=confirm,
            _set_processing_location=set_location,
            _set_status=set_status,
        )
        error = SimpleNamespace(
            code="MONTHLY_AUDIO_QUOTA_EXCEEDED",
            message="quota exhausted",
        )

        switched = MainWindow._offer_local_processing(
            window,
            error,
            action="транскрибацию",
        )

        self.assertTrue(switched)
        self.assertIn(
            "Лимит облачной обработки исчерпан",
            confirm.call_args.args[0],
        )
        set_location.assert_called_once_with(PROCESSING_LOCAL)
        set_status.assert_called_once_with(
            "Включена локальная обработка"
        )

    def test_stop_media_import_does_not_wait_for_inflight_cloud_turn(self) -> None:
        from pretty_listener.ui import MainWindow

        key = ("cloud-media-job", 1)
        cloud_future: concurrent.futures.Future[object] = concurrent.futures.Future()
        finish = mock.Mock()
        window = SimpleNamespace(
            _importing_media=True,
            _media_active_turns={key: SimpleNamespace(mode="turn")},
            _cloud_media_turn_keys={key},
            _cloud_media_futures={key: cloud_future},
            _import_stop_requested=False,
            _import_paused=False,
            _media_import_pause_reason="paused",
            _media_import_stop_reason="old error",
            _media_import_queue=[object()],
            _media_turn_queue=[object()],
            _set_status=mock.Mock(),
            _refresh_transport_state=mock.Mock(),
            _finish_media_import=finish,
        )

        MainWindow._request_stop_media_import(window)

        self.assertTrue(window._import_stop_requested)
        self.assertEqual([], window._media_import_queue)
        self.assertEqual([], window._media_turn_queue)
        finish.assert_called_once_with(stopped=True)
        self.assertTrue(cloud_future.cancelled())

    def test_cloud_local_fallback_waits_for_model_before_submit(self) -> None:
        from pretty_listener.transcription import WhisperRuntime
        from pretty_listener.ui import MainWindow

        runtime = WhisperRuntime()
        key = MainWindow._model_key("small", runtime)
        submit_local = mock.Mock()
        begin_load = mock.Mock()
        window = SimpleNamespace(
            _closing=False,
            _discarded_live_job_ids=set(),
            _terminal_processing_job_ids=set(),
            _media_active_turns={},
            _runtime_for_model=lambda _model: runtime,
            _model_key=MainWindow._model_key,
            _local_model_is_ready=lambda *_args, **_kwargs: False,
            _cloud_local_fallback_pending=False,
            _local_fallback_target=None,
            _local_fallback_waiters=[],
            _pending_after_model_load=None,
            _pending_model_load_failure=None,
            _listening=False,
            _confirm_model_load=mock.Mock(return_value=True),
            _begin_model_load=begin_load,
            _submit_cloud_audio_locally=submit_local,
            _fail_cloud_audio_local_fallback=mock.Mock(),
        )
        window._run_local_fallback_waiters = lambda: (
            MainWindow._run_local_fallback_waiters(window)
        )
        window._fail_local_fallback_waiters = lambda message: (
            MainWindow._fail_local_fallback_waiters(window, message)
        )

        MainWindow._queue_cloud_audio_local_fallback(
            window,
            context="live_self",
            dialog_id=7,
            job_id="live-fallback",
            audio=object(),
            operation_key=None,
            model_size="small",
            live_mode=True,
        )

        submit_local.assert_not_called()
        begin_load.assert_called_once_with(
            "small",
            runtime,
            key,
            live_mode=True,
        )
        self.assertTrue(window._cloud_local_fallback_pending)

        window._pending_after_model_load()

        submit_local.assert_called_once()
        self.assertFalse(window._cloud_local_fallback_pending)
        self.assertEqual([], window._local_fallback_waiters)

    def test_cloud_local_fallback_decline_finishes_media_import(self) -> None:
        from pretty_listener.transcription import WhisperRuntime
        from pretty_listener.ui import MainWindow

        runtime = WhisperRuntime()
        operation_key = ("media-fallback", 1)
        finish = mock.Mock()
        window = SimpleNamespace(
            _closing=False,
            _discarded_live_job_ids=set(),
            _terminal_processing_job_ids=set(),
            _media_active_turns={operation_key: object()},
            _runtime_for_model=lambda _model: runtime,
            _model_key=MainWindow._model_key,
            _local_model_is_ready=lambda *_args, **_kwargs: False,
            _cloud_local_fallback_pending=False,
            _local_fallback_target=None,
            _local_fallback_waiters=[],
            _pending_after_model_load=None,
            _pending_model_load_failure=None,
            _listening=False,
            _confirm_model_load=mock.Mock(return_value=False),
            _begin_model_load=mock.Mock(),
            _media_import_stop_reason=None,
            _import_stop_requested=False,
            _media_turn_queue=[object()],
            _finish_media_import=finish,
        )
        window._run_local_fallback_waiters = lambda: (
            MainWindow._run_local_fallback_waiters(window)
        )
        window._fail_local_fallback_waiters = lambda message: (
            MainWindow._fail_local_fallback_waiters(window, message)
        )
        window._reject_pending_model_load = lambda message: (
            MainWindow._reject_pending_model_load(window, message)
        )
        window._fail_cloud_audio_local_fallback = lambda **kwargs: (
            MainWindow._fail_cloud_audio_local_fallback(window, **kwargs)
        )

        MainWindow._queue_cloud_audio_local_fallback(
            window,
            context="media_turn",
            dialog_id=3,
            job_id="media-fallback",
            audio=(object(),),
            operation_key=operation_key,
            model_size="small",
            live_mode=False,
        )

        window._begin_model_load.assert_not_called()
        self.assertTrue(window._import_stop_requested)
        self.assertEqual([], window._media_turn_queue)
        self.assertIn(
            "отменена пользователем",
            window._media_import_stop_reason,
        )
        finish.assert_called_once_with(stopped=True)

    def test_model_load_failure_rejects_fallback_waiter(self) -> None:
        from pretty_listener.ui import MainWindow

        reject = mock.Mock()
        window = SimpleNamespace(
            _model_loading=True,
            _model_load_is_live=False,
            _pending_after_model_load=mock.Mock(),
            _pending_model_load_failure=reject,
            _pending_summary_model_pull=None,
            _invalidate_model_load_callbacks=mock.Mock(),
            _finish_model_load_ui=mock.Mock(),
            _recreate_transcription_after_model_load_failure=mock.Mock(),
            _set_status=mock.Mock(),
            _show_warning=mock.Mock(),
            _reject_pending_model_load=lambda message: (
                MainWindow._reject_pending_model_load(window, message)
            ),
        )

        MainWindow._finish_model_load_failed(window, "runtime missing")

        reject.assert_called_once_with("runtime missing")
        window._recreate_transcription_after_model_load_failure.assert_called_once_with(
            live_mode=False
        )

    def test_stale_model_callbacks_do_not_finish_newer_load(self) -> None:
        from pretty_listener.transcription import WhisperRuntime
        from pretty_listener.ui import MainWindow

        runtime = WhisperRuntime()
        active_key = MainWindow._model_key("small", runtime)
        stale_key = MainWindow._model_key("tiny", runtime)
        window = SimpleNamespace(
            _closing=False,
            _model_loading=True,
            _model_load_active_generation=22,
            _model_load_key=active_key,
            _finish_model_load_failed=mock.Mock(),
        )

        MainWindow._on_model_load_failed(
            window,
            (21, stale_key, "stale failure"),
        )
        MainWindow._on_model_load_ready(
            window,
            (21, stale_key, runtime),
        )

        window._finish_model_load_failed.assert_not_called()
        self.assertTrue(window._model_loading)
        self.assertEqual(active_key, window._model_load_key)

    def test_stop_cached_model_preload_rejects_fallback_waiter(self) -> None:
        from pretty_listener.ui import MainWindow

        reject = mock.Mock()
        preload: concurrent.futures.Future[object] = concurrent.futures.Future()
        window = SimpleNamespace(
            _model_loading=True,
            _model_load_is_live=False,
            _model_install_cancel_event=None,
            _model_install_future=None,
            _active_model_download_job_id=None,
            _model_preload_future=preload,
            _invalidate_model_load_callbacks=mock.Mock(),
            transcription=object(),
            _stop_worker_service=mock.Mock(),
            _preloaded_model_keys={object()},
            _finish_model_load_ui=mock.Mock(),
            _recreate_transcription_after_model_load_failure=mock.Mock(),
            _pending_after_model_load=mock.Mock(),
            _pending_model_load_failure=reject,
            _local_fallback_waiters=[],
            _cloud_local_fallback_pending=True,
            _local_fallback_target=(object(), False),
            _live_fallback_abort_pending=False,
            _importing_media=False,
            _set_status=mock.Mock(),
            _reject_pending_model_load=lambda message: (
                MainWindow._reject_pending_model_load(window, message)
            ),
        )

        MainWindow._stop_current_work(window)

        self.assertTrue(preload.cancelled())
        reject.assert_called_once_with(
            "Подготовка локальной модели остановлена."
        )
        self.assertEqual(set(), window._preloaded_model_keys)


if __name__ == "__main__":
    unittest.main()
