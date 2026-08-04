from __future__ import annotations

import importlib.util
import concurrent.futures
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
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import (
            QApplication,
            QDialog,
            QDialogButtonBox,
            QComboBox,
            QScrollArea,
            QTabWidget,
        )

        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp_dir}):
                repository = TranscriptRepository(Path(temp_dir) / "ui.sqlite3")
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
                captured = {}

                def close_settings_dialog() -> None:
                    active = app.activeModalWidget()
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
                    if active is not None:
                        active.reject()

                try:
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
                finally:
                    window.close()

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
                window = MainWindow(repository=repository, audio_backend=FakeAudioBackend())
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

        app = QApplication.instance() or QApplication([])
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
