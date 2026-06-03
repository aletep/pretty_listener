from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pretty_listener.settings import (
    ChatExportSettings,
    DEVICE_AUTO,
    DEVICE_CUDA,
    TranscriptionSettings,
    load_chat_export_settings,
    load_transcription_settings,
    save_chat_export_settings,
    save_transcription_settings,
)


class SettingsTest(unittest.TestCase):
    def test_settings_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            settings = TranscriptionSettings(
                model_size="medium",
                device_mode=DEVICE_CUDA,
                device_index=1,
                worker_limit=4,
            )

            save_transcription_settings(settings, path)
            loaded = load_transcription_settings(path)

        self.assertEqual(settings, loaded)

    def test_invalid_settings_are_normalized(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            path.write_text(
                json.dumps(
                    {
                        "model_size": "huge",
                        "device_mode": "rocm",
                        "device_index": -5,
                        "worker_limit": 999,
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch("pretty_listener.settings.os.cpu_count", return_value=8):
                loaded = load_transcription_settings(path)

        self.assertEqual("small", loaded.model_size)
        self.assertEqual(DEVICE_AUTO, loaded.device_mode)
        self.assertIsNone(loaded.device_index)
        self.assertEqual(8, loaded.worker_limit)

    def test_export_settings_share_json_without_overwriting_transcription(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            save_transcription_settings(
                TranscriptionSettings(model_size="medium"),
                path,
            )
            save_chat_export_settings(
                ChatExportSettings(
                    export_format="pdf",
                    time_format="ru",
                    speaker_mode="name_source",
                ),
                path,
            )

            transcription = load_transcription_settings(path)
            export = load_chat_export_settings(path)

        self.assertEqual("medium", transcription.model_size)
        self.assertEqual("pdf", export.export_format)
        self.assertEqual("ru", export.time_format)
        self.assertEqual("name_source", export.speaker_mode)

    def test_export_settings_keep_multiple_formats(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            save_chat_export_settings(
                ChatExportSettings(
                    export_formats=("txt", "pdf", "docx"),
                    time_format="iso",
                    speaker_mode="name",
                ),
                path,
            )

            export = load_chat_export_settings(path)

        self.assertEqual("txt", export.export_format)
        self.assertEqual(("txt", "pdf", "docx"), export.export_formats)

    def test_export_settings_allow_omitting_time_and_speaker(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            save_chat_export_settings(
                ChatExportSettings(time_format="none", speaker_mode="none"),
                path,
            )

            export = load_chat_export_settings(path)

        self.assertEqual("none", export.time_format)
        self.assertEqual("none", export.speaker_mode)


if __name__ == "__main__":
    unittest.main()
