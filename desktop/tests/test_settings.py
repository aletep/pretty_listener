from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pretty_listener.settings import (
    ChatExportSettings,
    DEVICE_AUTO,
    DEVICE_CUDA,
    DEVICE_METAL,
    DIARIZATION_COMMUNITY,
    DIARIZATION_LEGACY,
    LANGUAGE_ENGLISH,
    LANGUAGE_FRENCH,
    LANGUAGE_GERMAN,
    LANGUAGE_ITALIAN,
    LANGUAGE_PORTUGUESE,
    LANGUAGE_SPANISH,
    LANGUAGE_SYSTEM,
    ModelDownloadSettings,
    PROCESSING_CLOUD,
    PROCESSING_LOCAL,
    ProcessingSettings,
    SummaryExportSettings,
    SummarySettings,
    THEME_BLACK,
    THEME_SYSTEM,
    TranscriptionSettings,
    UiSettings,
    load_chat_export_settings,
    load_model_download_settings,
    load_processing_settings,
    load_summary_export_settings,
    load_summary_settings,
    load_transcription_settings,
    load_ui_settings,
    save_chat_export_settings,
    save_model_download_settings,
    save_processing_settings,
    save_summary_export_settings,
    save_summary_settings,
    save_transcription_settings,
    save_ui_settings,
)
from pretty_listener.summary import (
    SUMMARY_BACKEND_API,
    SUMMARY_BACKEND_AUTO,
    SUMMARY_BACKEND_BUILTIN_GGUF,
    SUMMARY_CONTEXT_TOKENS,
    SUMMARY_MAX_CONTEXT_TOKENS,
    SUMMARY_MIN_CONTEXT_TOKENS,
    SUMMARY_MODEL_AUTO,
    SummaryApiProfile,
)


class SettingsTest(unittest.TestCase):
    def test_processing_settings_default_local_and_roundtrip_cloud(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"

            self.assertEqual(PROCESSING_LOCAL, load_processing_settings(path).location)
            save_transcription_settings(
                TranscriptionSettings(model_size="medium"),
                path,
            )
            save_processing_settings(
                ProcessingSettings(location=PROCESSING_CLOUD),
                path,
            )

            loaded = load_processing_settings(path)
            transcription = load_transcription_settings(path)

        self.assertEqual(PROCESSING_CLOUD, loaded.location)
        self.assertEqual("medium", transcription.model_size)

    def test_processing_settings_normalize_unknown_location_to_local(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            path.write_text(
                json.dumps({"processing_location": "external-service"}),
                encoding="utf-8",
            )

            loaded = load_processing_settings(path)

        self.assertEqual(PROCESSING_LOCAL, loaded.location)

    def test_transcription_settings_default_to_parakeet(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            loaded = load_transcription_settings(Path(temp_dir) / "missing.json")

        self.assertEqual("parakeet", TranscriptionSettings().model_size)
        self.assertEqual("turbo", TranscriptionSettings().live_model_size)
        self.assertEqual("parakeet", loaded.model_size)
        self.assertEqual("turbo", loaded.live_model_size)

    def test_legacy_settings_migrate_live_model_to_turbo(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            path.write_text(json.dumps({"model_size": "small"}), encoding="utf-8")

            loaded = load_transcription_settings(path)

        self.assertEqual("small", loaded.model_size)
        self.assertEqual("turbo", loaded.live_model_size)

    def test_parakeet_model_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            save_transcription_settings(
                TranscriptionSettings(model_size="parakeet"),
                path,
            )

            loaded = load_transcription_settings(path)

        self.assertEqual("parakeet", loaded.model_size)

    def test_ui_settings_accept_all_explicit_interface_languages(self) -> None:
        for language in (
            LANGUAGE_ENGLISH,
            LANGUAGE_GERMAN,
            LANGUAGE_FRENCH,
            LANGUAGE_ITALIAN,
            LANGUAGE_SPANISH,
            LANGUAGE_PORTUGUESE,
        ):
            with self.subTest(language=language):
                self.assertEqual(
                    language,
                    UiSettings(language_mode=language).normalized().language_mode,
                )

    def test_ui_sidebar_width_roundtrip_and_normalize(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            save_transcription_settings(TranscriptionSettings(model_size="medium"), path)
            save_ui_settings(
                UiSettings(
                    dialog_sidebar_width=475,
                    theme_mode=THEME_BLACK,
                    language_mode=LANGUAGE_ENGLISH,
                ),
                path,
            )

            loaded = load_ui_settings(path)
            transcription = load_transcription_settings(path)

            save_ui_settings(
                UiSettings(
                    dialog_sidebar_width=20,
                    theme_mode="unsupported",
                    language_mode="unsupported",
                ),
                path,
            )
            normalized = load_ui_settings(path)

        self.assertEqual(475, loaded.dialog_sidebar_width)
        self.assertEqual(THEME_BLACK, loaded.theme_mode)
        self.assertEqual(LANGUAGE_ENGLISH, loaded.language_mode)
        self.assertEqual("medium", transcription.model_size)
        self.assertEqual(300, normalized.dialog_sidebar_width)
        self.assertEqual(THEME_SYSTEM, normalized.theme_mode)
        self.assertEqual(LANGUAGE_SYSTEM, normalized.language_mode)

    def test_model_download_settings_roundtrip_and_normalize(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            save_model_download_settings(
                ModelDownloadSettings(route_mode="direct", profile="stable"),
                path,
            )

            loaded = load_model_download_settings(path)

        self.assertEqual("direct", loaded.route_mode)
        self.assertEqual("stable", loaded.profile)
        self.assertEqual(
            ModelDownloadSettings(),
            ModelDownloadSettings(route_mode="invalid", profile="invalid").normalized(),
        )

    def test_settings_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            settings = TranscriptionSettings(
                model_size="medium",
                live_model_size="small",
                device_mode=DEVICE_CUDA,
                device_index=1,
                worker_limit=4,
            )

            save_transcription_settings(settings, path)
            loaded = load_transcription_settings(path)

        self.assertEqual(settings, loaded)

    def test_live_model_rejects_offline_parakeet(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            path.write_text(
                json.dumps(
                    {
                        "model_size": "parakeet",
                        "live_model_size": "parakeet",
                    }
                ),
                encoding="utf-8",
            )

            loaded = load_transcription_settings(path)

        self.assertEqual("parakeet", loaded.model_size)
        self.assertEqual("turbo", loaded.live_model_size)

    def test_diarization_backend_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            save_transcription_settings(
                TranscriptionSettings(diarization_backend=DIARIZATION_LEGACY),
                path,
            )

            loaded = load_transcription_settings(path)

        self.assertEqual(DIARIZATION_LEGACY, loaded.diarization_backend)

    def test_invalid_diarization_backend_falls_back_to_community(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            path.write_text(
                json.dumps({"diarization_backend": "unknown-backend"}),
                encoding="utf-8",
            )

            loaded = load_transcription_settings(path)

        self.assertEqual(DIARIZATION_COMMUNITY, loaded.diarization_backend)

    def test_invalid_settings_are_normalized(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            path.write_text(
                json.dumps(
                    {
                        "model_size": "huge",
                        "live_model_size": "huge",
                        "device_mode": "rocm",
                        "device_index": -5,
                        "worker_limit": 999,
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch("pretty_listener.settings.os.cpu_count", return_value=8):
                loaded = load_transcription_settings(path)

        self.assertEqual("parakeet", loaded.model_size)
        self.assertEqual("turbo", loaded.live_model_size)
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

    def test_summary_export_settings_are_independent_from_chat_export(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            save_chat_export_settings(
                ChatExportSettings(export_formats=("pdf", "docx")),
                path,
            )
            save_summary_export_settings(
                SummaryExportSettings(export_formats=("md", "html", "txt")),
                path,
            )

            chat_export = load_chat_export_settings(path)
            summary_export = load_summary_export_settings(path)

        self.assertEqual(("pdf", "docx"), chat_export.export_formats)
        self.assertEqual("md", summary_export.export_format)
        self.assertEqual(("md", "html", "txt"), summary_export.export_formats)

    def test_summary_export_settings_normalize_invalid_and_duplicate_formats(self) -> None:
        normalized = SummaryExportSettings(
            export_format="invalid",
            export_formats=("docx", "docx", "invalid", "csv"),
        ).normalized()

        self.assertEqual("docx", normalized.export_format)
        self.assertEqual(("docx", "csv"), normalized.export_formats)

        default = SummaryExportSettings(
            export_format="invalid",
            export_formats=(),
        ).normalized()
        self.assertEqual("txt", default.export_format)
        self.assertEqual(("txt",), default.export_formats)

    def test_summary_settings_share_json_without_overwriting_others(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            save_transcription_settings(TranscriptionSettings(model_size="medium"), path)
            save_chat_export_settings(ChatExportSettings(export_format="pdf"), path)
            save_summary_settings(
                SummarySettings(
                    backend=SUMMARY_BACKEND_BUILTIN_GGUF,
                    model_name="qwen3:8b-q4_K_M",
                    device_mode=DEVICE_CUDA,
                    device_index=0,
                    local_gguf_path="/tmp/custom-model.gguf",
                ),
                path,
            )

            transcription = load_transcription_settings(path)
            export = load_chat_export_settings(path)
            summary = load_summary_settings(path)

        self.assertEqual("medium", transcription.model_size)
        self.assertEqual("pdf", export.export_format)
        self.assertEqual(SUMMARY_BACKEND_BUILTIN_GGUF, summary.backend)
        self.assertEqual("qwen3:8b-q4_K_M", summary.model_name)
        self.assertEqual(DEVICE_CUDA, summary.device_mode)
        self.assertEqual(0, summary.device_index)
        self.assertEqual("/tmp/custom-model.gguf", summary.local_gguf_path)

    def test_summary_settings_default_to_auto_model_and_device(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"

            summary = load_summary_settings(path)

        self.assertEqual(SUMMARY_MODEL_AUTO, summary.model_name)
        self.assertEqual(SUMMARY_BACKEND_AUTO, summary.backend)
        self.assertEqual(DEVICE_AUTO, summary.device_mode)
        self.assertIsNone(summary.device_index)
        self.assertEqual(SUMMARY_CONTEXT_TOKENS, summary.context_tokens)

    def test_summary_context_tokens_roundtrip_without_overwriting_legacy_keys(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            path.write_text(
                json.dumps({"model_size": "medium", "legacy_extension": True}),
                encoding="utf-8",
            )

            save_summary_settings(SummarySettings(context_tokens=12_288), path)
            loaded = load_summary_settings(path)
            payload = json.loads(path.read_text(encoding="utf-8"))

        self.assertEqual(12_288, loaded.context_tokens)
        self.assertEqual(12_288, payload["summary_context_tokens"])
        self.assertEqual("medium", payload["model_size"])
        self.assertTrue(payload["legacy_extension"])

    def test_summary_context_tokens_normalize_invalid_and_out_of_range_values(self) -> None:
        cases = (
            (None, SUMMARY_CONTEXT_TOKENS),
            ("invalid", SUMMARY_CONTEXT_TOKENS),
            (True, SUMMARY_CONTEXT_TOKENS),
            (0, SUMMARY_MIN_CONTEXT_TOKENS),
            (-99, SUMMARY_MIN_CONTEXT_TOKENS),
            (999_999, SUMMARY_MAX_CONTEXT_TOKENS),
            ("12288", 12_288),
        )
        for raw_value, expected in cases:
            with self.subTest(raw_value=raw_value):
                with tempfile.TemporaryDirectory() as temp_dir:
                    path = Path(temp_dir) / "settings.json"
                    path.write_text(
                        json.dumps({"summary_context_tokens": raw_value}),
                        encoding="utf-8",
                    )

                    loaded = load_summary_settings(path)

                self.assertEqual(expected, loaded.context_tokens)

    def test_summary_settings_accept_metal_without_device_index(self) -> None:
        summary = SummarySettings(
            device_mode=DEVICE_METAL,
            device_index=3,
        ).normalized()

        self.assertEqual(DEVICE_METAL, summary.device_mode)
        self.assertIsNone(summary.device_index)

    def test_summary_settings_ignore_non_gguf_local_model_path(self) -> None:
        settings = SummarySettings(local_gguf_path="/tmp/model.bin").normalized()

        self.assertIsNone(settings.local_gguf_path)

    def test_summary_api_settings_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            save_summary_settings(
                SummarySettings(
                    backend=SUMMARY_BACKEND_API,
                    api_provider="deepseek",
                    api_profiles={
                        "deepseek": SummaryApiProfile(
                            provider="deepseek",
                            base_url="https://api.deepseek.com",
                            model="deepseek-chat",
                            api_key="secret-key",
                            context_budget_chars=72_000,
                        )
                    },
                ),
                path,
            )

            summary = load_summary_settings(path)

        self.assertEqual(SUMMARY_BACKEND_API, summary.backend)
        self.assertEqual("deepseek", summary.api_provider)
        profile = summary.active_api_profile()
        self.assertEqual("https://api.deepseek.com", profile.base_url)
        self.assertEqual("deepseek-chat", profile.model)
        self.assertEqual("secret-key", profile.api_key)
        self.assertEqual(72_000, profile.context_budget_chars)

    @unittest.skipIf(os.name == "nt", "Windows permissions are controlled by ACLs")
    def test_settings_file_is_private(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"

            save_summary_settings(
                SummarySettings(
                    backend=SUMMARY_BACKEND_API,
                    api_profiles={
                        "deepseek": SummaryApiProfile(
                            provider="deepseek",
                            base_url="https://api.deepseek.com",
                            model="deepseek-chat",
                            api_key="secret-key",
                        )
                    },
                ),
                path,
            )

            mode = stat.S_IMODE(path.stat().st_mode)

        self.assertEqual(0o600, mode)

    def test_failed_atomic_replace_keeps_previous_settings(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            save_transcription_settings(TranscriptionSettings(model_size="small"), path)

            with mock.patch(
                "pretty_listener.settings.os.replace",
                side_effect=OSError("disk error"),
            ):
                with self.assertRaises(OSError):
                    save_transcription_settings(
                        TranscriptionSettings(model_size="medium"),
                        path,
                    )

            loaded = load_transcription_settings(path)
            temporary_files = list(path.parent.glob(".settings.json.*.tmp"))

        self.assertEqual("small", loaded.model_size)
        self.assertEqual([], temporary_files)


if __name__ == "__main__":
    unittest.main()
