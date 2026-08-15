from __future__ import annotations

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class FakeAudioBackend:
    def start(self, **_kwargs: object) -> None:
        pass

    def stop(self) -> None:
        pass


@unittest.skipIf(importlib.util.find_spec("PySide6") is None, "PySide6 is not installed")
class EditingUiTest(unittest.TestCase):
    """End-to-end contracts for the two user-editable transcript surfaces."""

    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        from pretty_listener.models import TranscriptionResult
        from pretty_listener.storage import TranscriptRepository
        from pretty_listener.ui import MainWindow

        self._temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp_dir.cleanup)
        self._environment = mock.patch.dict(
            os.environ,
            {"XDG_DATA_HOME": self._temp_dir.name},
        )
        self._environment.start()
        self.addCleanup(self._environment.stop)
        self.database_path = Path(self._temp_dir.name) / "editing-ui.sqlite3"
        self.repository = TranscriptRepository(self.database_path)
        self.addCleanup(self.repository.close)

        self.first_dialog = self.repository.create_dialog("First call")
        self.first_utterance = self.repository.insert(
            TranscriptionResult(
                source="remote",
                started_at=10.0,
                ended_at=12.0,
                recognized_at=13.0,
                language="ru",
                language_probability=0.91,
                text="Первая распознанная фраза",
                device_name="media:first.mp4",
            ),
            self.first_dialog.id,
        )
        self.second_utterance = self.repository.insert(
            TranscriptionResult(
                source="self",
                started_at=14.0,
                ended_at=15.0,
                recognized_at=16.0,
                language="ru",
                language_probability=0.97,
                text="Вторая фраза",
                device_name="microphone:test",
            ),
            self.first_dialog.id,
        )
        self.older_summary = self.repository.insert_dialog_summary(
            dialog_id=self.first_dialog.id,
            model_name="qwen-old",
            model_label="Qwen old",
            prompt_version="summary-v1",
            summary_text="OLD SELECTED SUMMARY",
            source_utterance_count=1,
            created_at=100.0,
            completed_at=101.0,
        )
        self.latest_summary = self.repository.insert_dialog_summary(
            dialog_id=self.first_dialog.id,
            model_name="qwen-new",
            model_label="Qwen new",
            prompt_version="summary-v1",
            summary_text="LATEST SUMMARY",
            source_utterance_count=2,
            created_at=200.0,
            completed_at=201.0,
        )
        self.second_dialog = self.repository.create_dialog("Second call")

        # Editing contracts are independent of cloud-session restoration.  The
        # zero-delay restore timer can briefly disable edit buttons while its
        # keyring future is in flight, making a click-based test depend on host
        # keyring latency rather than editor behavior.
        with mock.patch.object(
            MainWindow,
            "_restore_cloud_session",
            return_value=None,
        ):
            self.window = MainWindow(
                repository=self.repository,
                audio_backend=FakeAudioBackend(),
            )
        self.addCleanup(self._cleanup_window)
        self.window._load_dialogs(
            select_dialog_id=self.first_dialog.id,
            load_chat=True,
        )
        self.window.show()
        self.app.processEvents()

    def _cleanup_window(self) -> None:
        window = getattr(self, "window", None)
        if window is not None and not getattr(window, "_closing", False):
            # A failed assertion must never leave a modal dirty-edit prompt behind.
            with mock.patch.object(
                window,
                "_ask_pending_edit_action",
                return_value="discard",
                create=True,
            ):
                window.close()
            self.app.processEvents()

    def _select_summary(self, summary_id: int) -> None:
        index = self.window.summary_version_combo.findData(summary_id)
        self.assertGreaterEqual(index, 0, f"summary {summary_id} is absent from combo")
        self.window.summary_version_combo.setCurrentIndex(index)
        self.app.processEvents()
        self.assertEqual(summary_id, self.window.summary_version_combo.currentData())

    def _begin_summary_edit(self, summary_id: int | None = None) -> None:
        self.window.tabs.setCurrentIndex(3)
        self._select_summary(summary_id or self.latest_summary.id)
        self.window.summary_edit_button.click()
        self.app.processEvents()

    def _summary_from_repository(self, summary_id: int):  # type: ignore[no-untyped-def]
        return next(
            summary
            for summary in self.repository.list_dialog_summaries(self.first_dialog.id)
            if summary.id == summary_id
        )

    def _dialog_row(self, dialog_id: int) -> int:
        from PySide6.QtCore import Qt

        for row in range(self.window.dialog_list.count()):
            item = self.window.dialog_list.item(row)
            if int(item.data(Qt.UserRole)) == dialog_id:
                return row
        self.fail(f"dialog {dialog_id} is absent from list")

    def test_summary_edit_save_ctrl_s_and_clean_exit(self) -> None:
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        self._begin_summary_edit()

        self.assertFalse(self.window.summary_text.isReadOnly())
        self.assertTrue(bool(self.window.summary_text.property("editing")))
        self.assertTrue(self.window.summary_edit_button.isHidden())
        self.assertFalse(self.window.summary_save_button.isHidden())
        self.assertFalse(self.window.summary_cancel_edit_button.isHidden())
        self.assertIn('#summaryText[editing="true"]', self.window.styleSheet())

        first_edit = "## Итог\nСохранено кнопкой."
        self.window.summary_text.setPlainText(first_edit)
        self.window.summary_save_button.click()
        self.app.processEvents()

        saved = self._summary_from_repository(self.latest_summary.id)
        self.assertEqual(first_edit, saved.summary_text)
        self.assertEqual(2, saved.revision)
        self.assertFalse(self.window.summary_text.isReadOnly())
        self.assertFalse(self.window.summary_text.document().isModified())

        shortcut_edit = "## Итог\nСохранено через Ctrl+S."
        self.window.summary_text.setPlainText(shortcut_edit)
        self.window.summary_text.setFocus()
        QTest.keyClick(self.window.summary_text, Qt.Key_S, Qt.ControlModifier)
        self.app.processEvents()

        saved = self._summary_from_repository(self.latest_summary.id)
        self.assertEqual(shortcut_edit, saved.summary_text)
        self.assertEqual(3, saved.revision)
        self.assertFalse(self.window.summary_text.isReadOnly())
        self.assertFalse(self.window.summary_text.document().isModified())

        with mock.patch.object(
            self.window,
            "_ask_pending_edit_action",
            side_effect=AssertionError("clean exit must not prompt"),
        ):
            self.window.summary_cancel_edit_button.click()
        self.app.processEvents()

        self.assertTrue(self.window.summary_text.isReadOnly())
        self.assertFalse(bool(self.window.summary_text.property("editing")))
        self.assertFalse(self.window.summary_edit_button.isHidden())
        self.assertTrue(self.window.summary_save_button.isHidden())
        self.assertTrue(self.window.summary_cancel_edit_button.isHidden())
        self.assertEqual(shortcut_edit, self.window.summary_text.toPlainText())

    def test_resolve_pending_edit_supports_cancel_discard_and_save(self) -> None:
        original = self.latest_summary.summary_text
        self._begin_summary_edit()
        self.window.summary_text.setPlainText("unsaved")

        with mock.patch.object(
            self.window,
            "_ask_pending_edit_action",
            return_value="cancel",
        ) as ask:
            self.assertFalse(self.window._resolve_pending_edit())
        ask.assert_called_once_with()
        self.assertFalse(self.window.summary_text.isReadOnly())
        self.assertEqual("unsaved", self.window.summary_text.toPlainText())

        with mock.patch.object(
            self.window,
            "_ask_pending_edit_action",
            return_value="discard",
        ):
            self.assertTrue(self.window._resolve_pending_edit())
        self.assertTrue(self.window.summary_text.isReadOnly())
        self.assertEqual(original, self._summary_from_repository(self.latest_summary.id).summary_text)

        self._begin_summary_edit()
        self.window.summary_text.setPlainText("saved by navigation guard")
        with mock.patch.object(
            self.window,
            "_ask_pending_edit_action",
            return_value="save",
        ):
            self.assertTrue(self.window._resolve_pending_edit())
        self.assertTrue(self.window.summary_text.isReadOnly())
        self.assertEqual(
            "saved by navigation guard",
            self._summary_from_repository(self.latest_summary.id).summary_text,
        )

    def test_summary_save_error_keeps_dirty_editor_open(self) -> None:
        self._begin_summary_edit()
        self.window.summary_text.setPlainText("must remain in editor")

        with (
            mock.patch.object(
                self.repository,
                "update_dialog_summary_text",
                side_effect=RuntimeError("database unavailable"),
            ),
            mock.patch.object(self.window, "_show_warning") as warning,
        ):
            self.window.summary_save_button.click()
        self.app.processEvents()

        warning.assert_called_once()
        self.assertIn("database unavailable", warning.call_args.args[0])
        self.assertFalse(self.window.summary_text.isReadOnly())
        self.assertIsNotNone(self.window._edit_session)
        self.assertEqual("must remain in editor", self.window.summary_text.toPlainText())
        self.assertEqual(
            self.latest_summary.summary_text,
            self._summary_from_repository(self.latest_summary.id).summary_text,
        )

    def test_dirty_tab_switch_cancel_stays_and_discard_switches(self) -> None:
        self._begin_summary_edit()
        self.window.summary_text.setPlainText("dirty tab text")

        with mock.patch.object(
            self.window,
            "_ask_pending_edit_action",
            return_value="cancel",
        ):
            self.window.chat_tab_button.click()
        self.app.processEvents()

        self.assertEqual(3, self.window.tabs.currentIndex())
        self.assertFalse(self.window.summary_text.isReadOnly())
        self.assertEqual("dirty tab text", self.window.summary_text.toPlainText())

        with mock.patch.object(
            self.window,
            "_ask_pending_edit_action",
            return_value="discard",
        ):
            self.window.chat_tab_button.click()
        self.app.processEvents()

        self.assertEqual(0, self.window.tabs.currentIndex())
        self.assertTrue(self.window.summary_text.isReadOnly())
        self.assertEqual(
            self.latest_summary.summary_text,
            self._summary_from_repository(self.latest_summary.id).summary_text,
        )

    def test_dirty_version_switch_cancel_restores_selection_then_save_switches(self) -> None:
        self._begin_summary_edit(self.latest_summary.id)
        self.window.summary_text.setPlainText("edited latest version")
        older_index = self.window.summary_version_combo.findData(self.older_summary.id)

        with mock.patch.object(
            self.window,
            "_ask_pending_edit_action",
            return_value="cancel",
        ):
            self.window.summary_version_combo.setCurrentIndex(older_index)
        self.app.processEvents()

        self.assertEqual(
            self.latest_summary.id,
            self.window.summary_version_combo.currentData(),
        )
        self.assertFalse(self.window.summary_text.isReadOnly())
        self.assertEqual("edited latest version", self.window.summary_text.toPlainText())

        with mock.patch.object(
            self.window,
            "_ask_pending_edit_action",
            return_value="save",
        ):
            self.window.summary_version_combo.setCurrentIndex(older_index)
        self.app.processEvents()

        self.assertEqual(
            "edited latest version",
            self._summary_from_repository(self.latest_summary.id).summary_text,
        )
        self.assertEqual(
            self.older_summary.id,
            self.window.summary_version_combo.currentData(),
        )
        self.assertTrue(self.window.summary_text.isReadOnly())
        self.assertEqual(
            self.older_summary.summary_text,
            self.window.summary_text.toPlainText(),
        )

    def test_dirty_dialog_switch_cancel_restores_row_then_save_switches(self) -> None:
        from PySide6.QtCore import Qt

        self._begin_summary_edit()
        self.window.summary_text.setPlainText("save before dialog switch")
        target_row = self._dialog_row(self.second_dialog.id)

        with mock.patch.object(
            self.window,
            "_ask_pending_edit_action",
            return_value="cancel",
        ):
            self.window.dialog_list.setCurrentRow(target_row)
        self.app.processEvents()

        self.assertEqual(self.first_dialog.id, self.window._active_dialog_id)
        self.assertEqual(
            self.first_dialog.id,
            self.window.dialog_list.currentItem().data(Qt.UserRole),
        )
        self.assertFalse(self.window.summary_text.isReadOnly())

        with mock.patch.object(
            self.window,
            "_ask_pending_edit_action",
            return_value="save",
        ):
            self.window.dialog_list.setCurrentRow(target_row)
        self.app.processEvents()

        self.assertEqual(self.second_dialog.id, self.window._active_dialog_id)
        self.assertTrue(self.window.summary_text.isReadOnly())
        self.assertEqual(
            "save before dialog switch",
            self._summary_from_repository(self.latest_summary.id).summary_text,
        )

    def test_dirty_close_cancel_keeps_window_alive_then_discard_closes(self) -> None:
        from pretty_listener.storage import TranscriptRepository

        self._begin_summary_edit()
        self.window.summary_text.setPlainText("discard on close")

        with mock.patch.object(
            self.window,
            "_ask_pending_edit_action",
            return_value="cancel",
        ):
            closed = self.window.close()
        self.app.processEvents()

        self.assertFalse(closed)
        self.assertFalse(self.window._closing)
        self.assertTrue(self.window.isVisible())
        self.assertEqual(2, len(self.repository.list_dialog_summaries(self.first_dialog.id)))

        with mock.patch.object(
            self.window,
            "_ask_pending_edit_action",
            return_value="discard",
        ):
            closed = self.window.close()
        self.app.processEvents()

        self.assertTrue(closed)
        self.assertTrue(self.window._closing)
        reopened = TranscriptRepository(self.database_path)
        try:
            summary = next(
                item
                for item in reopened.list_dialog_summaries(self.first_dialog.id)
                if item.id == self.latest_summary.id
            )
            self.assertEqual(self.latest_summary.summary_text, summary.summary_text)
        finally:
            reopened.close()
        self.window = None
        self.repository = None

    def test_dirty_close_save_persists_before_teardown(self) -> None:
        from pretty_listener.storage import TranscriptRepository

        self._begin_summary_edit()
        self.window.summary_text.setPlainText("saved while closing")

        with mock.patch.object(
            self.window,
            "_ask_pending_edit_action",
            return_value="save",
        ):
            self.assertTrue(self.window.close())
        self.app.processEvents()

        reopened = TranscriptRepository(self.database_path)
        try:
            summary = next(
                item
                for item in reopened.list_dialog_summaries(self.first_dialog.id)
                if item.id == self.latest_summary.id
            )
            self.assertEqual("saved while closing", summary.summary_text)
        finally:
            reopened.close()
        self.window = None
        self.repository = None

    def test_inline_utterance_edit_save_updates_repository_cache_and_search(self) -> None:
        original = self.first_utterance
        self.window.tabs.setCurrentIndex(0)
        self.window._begin_utterance_edit(original.id)
        self.app.processEvents()

        bubble = self.window._chat_bubbles_by_utterance_id[original.id]
        self.assertTrue(bubble.edit_button.isHidden())
        self.assertFalse(bubble.save_button.isHidden())
        self.assertFalse(bubble.cancel_edit_button.isHidden())
        self.assertFalse(bubble.text_edit.isReadOnly())
        self.assertTrue(bool(bubble.text_edit.property("editing")))

        corrected = "Первая исправленная фраза"
        bubble.text_edit.setPlainText(corrected)
        self.window._save_utterance_edit()
        self.app.processEvents()

        saved = next(
            item
            for item in self.repository.list_utterances(self.first_dialog.id)
            if item.id == original.id
        )
        self.assertEqual(corrected, saved.text)
        self.assertEqual(original.revision + 1, saved.revision)
        self.assertEqual(original.started_at, saved.started_at)
        self.assertEqual(original.ended_at, saved.ended_at)
        self.assertEqual(original.source, saved.source)
        self.assertEqual(original.speaker_id, saved.speaker_id)
        cached = next(item for item in self.window.chat.utterances if item.id == original.id)
        self.assertEqual(corrected, cached.text)

        bubble = self.window._chat_bubbles_by_utterance_id[original.id]
        self.assertFalse(bubble.text_edit.isReadOnly())
        self.assertFalse(bubble.text_edit.document().isModified())
        with mock.patch.object(
            self.window,
            "_ask_pending_edit_action",
            side_effect=AssertionError("clean utterance exit must not prompt"),
        ):
            bubble.cancel_edit_button.click()
        self.app.processEvents()

        bubble = self.window._chat_bubbles_by_utterance_id[original.id]
        self.assertFalse(bool(bubble.property("editing")))
        self.assertEqual(corrected, bubble.text_label.text())
        self.window.chat_search_input.setText("исправленная")
        self.app.processEvents()
        self.assertEqual("1/1", self.window.chat_search_count_label.text())

    def test_dirty_inline_utterance_blocks_dialog_switch_until_discard(self) -> None:
        original = self.first_utterance
        self.window.tabs.setCurrentIndex(0)
        self.window._begin_utterance_edit(original.id)
        bubble = self.window._chat_bubbles_by_utterance_id[original.id]
        bubble.text_edit.setPlainText("not saved")
        target_row = self._dialog_row(self.second_dialog.id)

        with mock.patch.object(
            self.window,
            "_ask_pending_edit_action",
            return_value="cancel",
        ):
            self.window.dialog_list.setCurrentRow(target_row)
        self.app.processEvents()
        self.assertEqual(self.first_dialog.id, self.window._active_dialog_id)
        self.assertEqual("not saved", bubble.text_edit.toPlainText())

        with mock.patch.object(
            self.window,
            "_ask_pending_edit_action",
            return_value="discard",
        ):
            self.window.dialog_list.setCurrentRow(target_row)
        self.app.processEvents()
        self.assertEqual(self.second_dialog.id, self.window._active_dialog_id)
        saved = next(
            item
            for item in self.repository.list_utterances(self.first_dialog.id)
            if item.id == original.id
        )
        self.assertEqual(original.text, saved.text)

    def test_summary_export_uses_selected_saved_version_not_latest(self) -> None:
        self._select_summary(self.older_summary.id)
        self.window.download_tab_button.click()
        self.app.processEvents()
        for checkbox in self.window.summary_export_format_checkboxes.values():
            checkbox.setChecked(False)
        self.window.summary_export_format_checkboxes["txt"].setChecked(True)
        output_dir = Path(self._temp_dir.name) / "summary-export"

        with (
            mock.patch(
                "pretty_listener.ui.QFileDialog.getExistingDirectory",
                return_value=str(output_dir),
            ),
            mock.patch.object(self.window, "_show_info"),
            mock.patch.object(self.window, "_show_warning") as warning,
        ):
            self.window.summary_export_save_button.click()
        self.app.processEvents()

        warning.assert_not_called()
        files = list(output_dir.glob("*.txt"))
        self.assertEqual(1, len(files))
        exported = files[0].read_text(encoding="utf-8")
        self.assertIn(self.older_summary.summary_text, exported)
        self.assertIn(f"Версия: #{self.older_summary.id}", exported)
        self.assertNotIn(self.latest_summary.summary_text, exported)

    def test_dialog_history_reload_does_not_replace_dirty_utterance_editor(self) -> None:
        from pretty_listener.models import TranscriptionResult

        self.window.tabs.setCurrentIndex(0)
        self.window._begin_utterance_edit(self.first_utterance.id)
        bubble = self.window._chat_bubbles_by_utterance_id[self.first_utterance.id]
        session = self.window._edit_session
        bubble.text_edit.setPlainText("dirty utterance survives refresh")

        inserted = self.repository.insert(
            TranscriptionResult(
                source="remote",
                started_at=30.0,
                ended_at=31.0,
                recognized_at=32.0,
                language="ru",
                language_probability=0.8,
                text="background refresh row",
            ),
            self.first_dialog.id,
        )
        self.window._load_dialog_history()
        self.app.processEvents()

        self.assertIs(session, self.window._edit_session)
        self.assertIs(
            bubble,
            self.window._chat_bubbles_by_utterance_id[self.first_utterance.id],
        )
        self.assertEqual(
            "dirty utterance survives refresh",
            bubble.text_edit.toPlainText(),
        )
        self.assertFalse(bubble.text_edit.isHidden())
        self.assertNotIn(inserted.id, [item.id for item in self.window.chat.utterances])

    def test_summary_versions_reload_does_not_replace_dirty_summary_editor(self) -> None:
        self._begin_summary_edit(self.latest_summary.id)
        session = self.window._edit_session
        combo_count = self.window.summary_version_combo.count()
        combo_index = self.window.summary_version_combo.currentIndex()
        self.window.summary_text.setPlainText("dirty summary survives refresh")

        inserted = self.repository.insert_dialog_summary(
            dialog_id=self.first_dialog.id,
            model_name="new-background-model",
            model_label="New background model",
            prompt_version="summary-v2",
            summary_text="background summary",
            source_utterance_count=2,
            created_at=300.0,
            completed_at=301.0,
        )
        self.window._load_summary_versions(select_summary_id=inserted.id)
        self.app.processEvents()

        self.assertIs(session, self.window._edit_session)
        self.assertEqual(combo_count, self.window.summary_version_combo.count())
        self.assertEqual(combo_index, self.window.summary_version_combo.currentIndex())
        self.assertEqual(
            self.latest_summary.id,
            self.window.summary_version_combo.currentData(),
        )
        self.assertEqual(
            "dirty summary survives refresh",
            self.window.summary_text.toPlainText(),
        )
        self.assertFalse(self.window.summary_text.isReadOnly())

    def test_dirty_summary_export_cancel_stops_and_save_exports_persisted_text(self) -> None:
        self._begin_summary_edit(self.latest_summary.id)
        edited_text = "summary persisted before export"
        self.window.summary_text.setPlainText(edited_text)
        for export_format, checkbox in self.window.summary_export_format_checkboxes.items():
            checkbox.setChecked(export_format == "txt")

        with (
            mock.patch.object(
                self.window,
                "_ask_pending_edit_action",
                return_value="cancel",
            ),
            mock.patch(
                "pretty_listener.ui.QFileDialog.getExistingDirectory"
            ) as choose_directory,
            mock.patch.object(
                self.window.summary_exporter,
                "export_summary",
            ) as export_summary,
        ):
            self.window._export_active_summary()

        choose_directory.assert_not_called()
        export_summary.assert_not_called()
        self.assertIsNotNone(self.window._edit_session)
        self.assertEqual(edited_text, self.window.summary_text.toPlainText())
        self.assertEqual(
            self.latest_summary.summary_text,
            self._summary_from_repository(self.latest_summary.id).summary_text,
        )

        output_dir = Path(self._temp_dir.name) / "guarded-summary-export"
        exported_path = output_dir / "saved.txt"
        with (
            mock.patch.object(
                self.window,
                "_ask_pending_edit_action",
                return_value="save",
            ),
            mock.patch(
                "pretty_listener.ui.QFileDialog.getExistingDirectory",
                return_value=str(output_dir),
            ) as choose_directory,
            mock.patch.object(
                self.window.summary_exporter,
                "export_summary",
                return_value=exported_path,
            ) as export_summary,
            mock.patch.object(self.window, "_show_info"),
        ):
            self.window._export_active_summary()

        choose_directory.assert_called_once()
        export_summary.assert_called_once()
        exported_summary = export_summary.call_args.args[1]
        self.assertEqual(self.latest_summary.id, exported_summary.id)
        self.assertEqual(edited_text, exported_summary.summary_text)
        self.assertEqual(
            edited_text,
            self._summary_from_repository(self.latest_summary.id).summary_text,
        )
        self.assertIsNone(self.window._edit_session)
        self.assertTrue(self.window.summary_text.isReadOnly())

    def test_external_summary_update_wins_on_clean_exit_and_local_discard(self) -> None:
        from pretty_listener.storage import TranscriptRepository

        external = TranscriptRepository(self.database_path)
        try:
            self._begin_summary_edit(self.latest_summary.id)
            external.update_dialog_summary_text(
                self.latest_summary.id,
                "external clean-exit summary",
            )

            with mock.patch.object(
                self.window,
                "_ask_pending_edit_action",
                side_effect=AssertionError("clean local buffer must not prompt"),
            ):
                self.assertTrue(self.window._resolve_pending_edit())
            self.assertEqual(
                "external clean-exit summary",
                self.window.summary_text.toPlainText(),
            )

            self._begin_summary_edit(self.latest_summary.id)
            self.window.summary_text.setPlainText("stale local summary")
            external.update_dialog_summary_text(
                self.latest_summary.id,
                "external discard summary",
            )
            with mock.patch.object(
                self.window,
                "_ask_pending_edit_action",
                return_value="discard",
            ):
                self.assertTrue(self.window._resolve_pending_edit())
            self.assertEqual(
                "external discard summary",
                self.window.summary_text.toPlainText(),
            )
            self.assertEqual(
                "external discard summary",
                self._summary_from_repository(self.latest_summary.id).summary_text,
            )
        finally:
            external.close()

    def test_external_utterance_update_wins_on_clean_exit_and_local_discard(self) -> None:
        from pretty_listener.storage import TranscriptRepository

        external = TranscriptRepository(self.database_path)
        try:
            self.window.tabs.setCurrentIndex(0)
            self.window._begin_utterance_edit(self.first_utterance.id)
            external.update_utterance_text(
                self.first_utterance.id,
                "external clean-exit utterance",
            )

            with mock.patch.object(
                self.window,
                "_ask_pending_edit_action",
                side_effect=AssertionError("clean local buffer must not prompt"),
            ):
                self.assertTrue(self.window._resolve_pending_edit())
            bubble = self.window._chat_bubbles_by_utterance_id[
                self.first_utterance.id
            ]
            self.assertEqual("external clean-exit utterance", bubble.text_label.text())
            cached = next(
                item
                for item in self.window.chat.utterances
                if item.id == self.first_utterance.id
            )
            self.assertEqual("external clean-exit utterance", cached.text)

            self.window._begin_utterance_edit(self.first_utterance.id)
            bubble.text_edit.setPlainText("stale local utterance")
            external.update_utterance_text(
                self.first_utterance.id,
                "external discard utterance",
            )
            with mock.patch.object(
                self.window,
                "_ask_pending_edit_action",
                return_value="discard",
            ):
                self.assertTrue(self.window._resolve_pending_edit())
            self.assertEqual("external discard utterance", bubble.text_label.text())
            cached = next(
                item
                for item in self.window.chat.utterances
                if item.id == self.first_utterance.id
            )
            self.assertEqual("external discard utterance", cached.text)
            persisted = next(
                item
                for item in self.repository.list_utterances(self.first_dialog.id)
                if item.id == self.first_utterance.id
            )
            self.assertEqual("external discard utterance", persisted.text)
        finally:
            external.close()


if __name__ == "__main__":
    unittest.main()
