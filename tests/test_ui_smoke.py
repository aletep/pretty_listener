from __future__ import annotations

import importlib.util
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock


class FakeAudioBackend:
    def start(self, **kwargs):  # type: ignore[no-untyped-def]
        pass

    def stop(self) -> None:
        pass


@unittest.skipIf(importlib.util.find_spec("PySide6") is None, "PySide6 is not installed")
class UiSmokeTest(unittest.TestCase):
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
                    self.assertEqual("●", window.start_button.text())
                    self.assertEqual("Ⅱ", window.pause_button.text())
                    self.assertEqual("■", window.stop_button.text())
                    self.assertEqual("⚙", window.settings_button.text())
                    self.assertEqual("Чат", window.chat_tab_button.text())
                    self.assertEqual("Собеседники", window.speakers_tab_button.text())
                    self.assertEqual("Скачивание", window.download_tab_button.text())
                    self.assertFalse(window.tabs.tabBar().isVisible())
                    self.assertFalse(hasattr(window, "export_settings_button"))
                    self.assertEqual("Скачать", window.export_save_button.text())
                    self.assertEqual(
                        ["Чат", "Собеседники", "Скачивание"],
                        [
                            window.tabs.tabText(index)
                            for index in range(window.tabs.count())
                        ],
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
                    self.assertEqual("CPU · int8", window.runtime_label.text())
                    self.assertIn("workers", window.settings_summary_label.text())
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
                    window.chat_tab_button.click()
                    self.assertEqual(0, window.tabs.currentIndex())
                    self.assertTrue(window.chat_tab_button.property("active"))

                    dialog = repository.create_dialog("Smoke")
                    window._load_dialogs(select_dialog_id=dialog.id, load_chat=True)
                    self.assertTrue(window.start_button.isEnabled())
                    self.assertTrue(window.rename_dialog_button.isEnabled())
                    self.assertTrue(window.delete_dialog_button.isEnabled())
                    self.assertTrue(window.export_save_button.isEnabled())

                    window._importing_media = True
                    window._update_start_enabled()
                    self.assertFalse(window.start_button.isEnabled())
                    self.assertFalse(window.recognize_button.isEnabled())
                    self.assertFalse(window.rename_dialog_button.isEnabled())
                    self.assertFalse(window.delete_dialog_button.isEnabled())
                    self.assertFalse(window.export_save_button.isEnabled())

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
                finally:
                    window.close()
                    repository.close()
        app.processEvents()

        self.assertEqual(
            "call · 01.06.2026 15:45",
            recognition_dialog_title("call", datetime(2026, 6, 1, 15, 45)),
        )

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
                    )

                    window._handle_model_load_progress(event)

                    self.assertEqual(50, window.processing_progress.value())
                    self.assertIn("Скачивание turbo", window.processing_progress.format())
                    self.assertIn("512.0 MB", window.processing_detail_label.text())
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
                    key = window._model_key("small", runtime)
                    window._model_loading = True
                    window._model_load_started_at = 1.0
                    window._model_load_model = "small"
                    window._pending_after_model_load = None

                    window._on_model_load_ready((key, runtime))

                    self.assertEqual("Модель small готова", window.status_label.text())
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


if __name__ == "__main__":
    unittest.main()
