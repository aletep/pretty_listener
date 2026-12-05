from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from pretty_listener.chat_export import (
    ChatExporter,
    export_file_path,
    format_export_row,
    safe_filename,
)
from pretty_listener.models import DialogSummary, Utterance
from pretty_listener.settings import ChatExportSettings


class ChatExportTest(unittest.TestCase):
    def test_export_row_uses_time_speaker_and_normalized_text(self) -> None:
        started_at = datetime(2026, 6, 3, 14, 25, 10).timestamp()
        utterance = Utterance(
            id=1,
            source="remote",
            started_at=started_at,
            ended_at=started_at + 1,
            recognized_at=started_at + 2,
            language="ru",
            language_probability=0.9,
            text="Да,\nя посмотрел\tзадачу.",
            duration_ms=1000,
            dialog_id=1,
            speaker_display_name="Алексей",
        )

        row = format_export_row(utterance, ChatExportSettings())

        self.assertEqual(
            "2026-06-03 14:25:10 / Алексей / Да, я посмотрел задачу.",
            row.line,
        )

    def test_speaker_modes(self) -> None:
        started_at = datetime(2026, 6, 3, 14, 25, 10).timestamp()
        self_utterance = self._utterance("self", started_at, "hello")
        remote_unknown = self._utterance("remote", started_at, "hello")

        self.assertEqual(
            "Я",
            format_export_row(self_utterance, ChatExportSettings()).speaker,
        )
        self.assertEqual(
            "Собеседник",
            format_export_row(remote_unknown, ChatExportSettings()).speaker,
        )
        self.assertEqual(
            "Собеседник",
            format_export_row(
                remote_unknown,
                ChatExportSettings(speaker_mode="source"),
            ).speaker,
        )
        self.assertEqual(
            "Собеседник (remote)",
            format_export_row(
                remote_unknown,
                ChatExportSettings(speaker_mode="name_source"),
            ).speaker,
        )

    def test_time_and_speaker_can_be_omitted(self) -> None:
        started_at = datetime(2026, 6, 3, 14, 25, 10).timestamp()
        utterance = self._utterance("remote", started_at, "Привет", "Алексей")

        self.assertEqual(
            "Алексей / Привет",
            format_export_row(
                utterance,
                ChatExportSettings(time_format="none"),
            ).line,
        )
        self.assertEqual(
            "2026-06-03 14:25:10 / Привет",
            format_export_row(
                utterance,
                ChatExportSettings(speaker_mode="none"),
            ).line,
        )
        self.assertEqual(
            "Привет",
            format_export_row(
                utterance,
                ChatExportSettings(time_format="none", speaker_mode="none"),
            ).line,
        )

    def test_safe_filename_and_collision_suffix(self) -> None:
        self.assertEqual("Созвон_1", safe_filename("Созвон №1"))
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir)
            exported_at = datetime(2026, 6, 3, 14, 25, 10)
            first = export_file_path(output_dir, "Созвон №1", "txt", exported_at)
            first.write_text("exists", encoding="utf-8")
            second = export_file_path(output_dir, "Созвон №1", "txt", exported_at)

        self.assertEqual("Созвон_1_20260603_142510-2.txt", second.name)

    def test_ascii_filename_at_byte_limit(self) -> None:
        exported_at = datetime(2026, 6, 3, 14, 25, 10)
        suffix = "_20260603_142510.md"
        fitting_title = "a" * (255 - len(suffix))

        for extra in ("", "b"):
            with self.subTest(extra=extra), tempfile.TemporaryDirectory() as temp_dir:
                path = export_file_path(
                    Path(temp_dir), fitting_title + extra, "md", exported_at
                )
                path.write_text("# Диалог\n", encoding="utf-8")
                self.assertEqual(fitting_title + suffix, path.name)

    def test_long_cyrillic_title_survives_repeated_markdown_exports(self) -> None:
        title = "я" * 120
        dialog = DialogSummary(
            id=1,
            title=title,
            created_at=1.0,
            updated_at=1.0,
            utterance_count=1,
            last_utterance_at=1.0,
        )
        settings = ChatExportSettings(
            export_format="md", time_format="none", speaker_mode="none"
        )
        exported_at = datetime(2026, 6, 3, 14, 25, 10)
        exporter = ChatExporter()

        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir)
            paths = [
                exporter.export_dialog(
                    dialog,
                    [self._utterance("remote", 1.0, f"Реплика {index}")],
                    settings,
                    output_dir,
                    exported_at=exported_at,
                )
                for index in range(1, 11)
            ]

            self.assertEqual(10, len(set(paths)))
            self.assertEqual(set(paths), set(output_dir.iterdir()))
            for index, path in enumerate(paths, start=1):
                collision_suffix = f"-{index}" if index > 1 else ""
                self.assertTrue(
                    path.name.endswith(f"_20260603_142510{collision_suffix}.md")
                )
                self.assertLessEqual(len(path.name.encode("utf-8")), 255)
            self.assertEqual(
                f"# {title}\n\nРеплика 1\n", paths[0].read_text(encoding="utf-8")
            )

    def test_writers_create_supported_formats(self) -> None:
        dialog = DialogSummary(
            id=1,
            title="Созвон",
            created_at=1.0,
            updated_at=1.0,
            utterance_count=1,
            last_utterance_at=1.0,
        )
        started_at = datetime(2026, 6, 3, 14, 25, 10).timestamp()
        utterances = [self._utterance("remote", started_at, "Привет", "Алексей")]

        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir)
            paths = [
                ChatExporter().export_dialog(
                    dialog,
                    utterances,
                    ChatExportSettings(export_format=export_format),
                    output_dir,
                    exported_at=datetime(2026, 6, 3, 14, 25, 10),
                )
                for export_format in ("txt", "md", "html", "csv", "pdf", "docx")
            ]

            for path in paths:
                self.assertTrue(path.exists(), path)
                self.assertGreater(path.stat().st_size, 0, path)
            self.assertIn("Алексей / Привет", paths[0].read_text(encoding="utf-8"))
            self.assertIn("# Созвон", paths[1].read_text(encoding="utf-8"))
            self.assertIn("<h1>Созвон</h1>", paths[2].read_text(encoding="utf-8"))
            self.assertIn(
                "datetime,speaker,text",
                paths[3].read_text(encoding="utf-8").splitlines()[0],
            )

    def test_csv_omits_disabled_columns(self) -> None:
        dialog = DialogSummary(
            id=1,
            title="Созвон",
            created_at=1.0,
            updated_at=1.0,
            utterance_count=1,
            last_utterance_at=1.0,
        )
        started_at = datetime(2026, 6, 3, 14, 25, 10).timestamp()
        utterances = [self._utterance("remote", started_at, "Привет", "Алексей")]

        with tempfile.TemporaryDirectory() as temp_dir:
            path = ChatExporter().export_dialog(
                dialog,
                utterances,
                ChatExportSettings(
                    export_format="csv",
                    time_format="none",
                    speaker_mode="none",
                ),
                Path(temp_dir),
                exported_at=datetime(2026, 6, 3, 14, 25, 10),
            )

            lines = path.read_text(encoding="utf-8").splitlines()

        self.assertEqual("text", lines[0])
        self.assertEqual("Привет", lines[1])


    @staticmethod
    def _utterance(
        source: str,
        started_at: float,
        text: str,
        speaker_display_name: str | None = None,
    ) -> Utterance:
        return Utterance(
            id=1,
            source=source,  # type: ignore[arg-type]
            started_at=started_at,
            ended_at=started_at + 1,
            recognized_at=started_at + 2,
            language="ru",
            language_probability=0.9,
            text=text,
            duration_ms=1000,
            dialog_id=1,
            speaker_display_name=speaker_display_name,
        )


if __name__ == "__main__":
    unittest.main()
