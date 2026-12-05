from __future__ import annotations

import csv
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from pretty_listener.models import DialogSummary, DialogSummaryResult
from pretty_listener.settings import SummaryExportSettings
from pretty_listener.summary_export import (
    SummaryExporter,
    summary_export_file_path,
    summary_export_metadata,
    summary_export_title,
)


class SummaryExportTest(unittest.TestCase):
    def setUp(self) -> None:
        completed_at = datetime(2026, 8, 12, 14, 25).timestamp()
        self.dialog = DialogSummary(
            id=7,
            title="Созвон & план",
            created_at=completed_at - 100,
            updated_at=completed_at,
            utterance_count=12,
            last_utterance_at=completed_at - 10,
        )
        self.summary = DialogSummaryResult(
            id=42,
            dialog_id=7,
            model_name="qwen3:4b-q4_K_M",
            model_label="Qwen3 4B",
            prompt_version="structured-v1",
            summary_text=(
                "## Итог\n"
                "- Согласовали & задачу\n"
                "- Срок: пятница\n"
                "\n"
                "## Риски\n"
                "Нужна проверка."
            ),
            source_utterance_count=12,
            created_at=completed_at - 20,
            completed_at=completed_at,
        )
        self.exported_at = datetime(2026, 8, 12, 14, 30)

    def test_writers_create_all_supported_formats_and_preserve_structure(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir)
            paths = {
                export_format: SummaryExporter().export_summary(
                    self.dialog,
                    self.summary,
                    SummaryExportSettings(export_format=export_format),
                    output_dir,
                    exported_at=self.exported_at,
                )
                for export_format in ("txt", "md", "html", "csv", "pdf", "docx")
            }

            for export_format, path in paths.items():
                self.assertTrue(path.exists(), export_format)
                self.assertGreater(path.stat().st_size, 0, export_format)
                self.assertEqual(
                    f"Созвон_план_Саммери_20260812_143000.{export_format}",
                    path.name,
                )

            txt = paths["txt"].read_text(encoding="utf-8")
            self.assertIn("Созвон & план — Саммери", txt)
            self.assertIn("Модель: Qwen3 4B", txt)
            self.assertIn(self.summary.summary_text, txt)

            markdown = paths["md"].read_text(encoding="utf-8")
            self.assertIn("# Созвон & план — Саммери", markdown)
            self.assertIn("\n---\n\n## Итог\n- Согласовали & задачу", markdown)

            html_text = paths["html"].read_text(encoding="utf-8")
            self.assertIn("Созвон &amp; план — Саммери", html_text)
            self.assertIn(
                '<pre class="summary">## Итог\n- Согласовали &amp; задачу',
                html_text,
            )

            with paths["csv"].open("r", encoding="utf-8", newline="") as handle:
                csv_rows = list(csv.reader(handle))
            self.assertEqual([["summary"], [self.summary.summary_text]], csv_rows)

            from docx import Document

            paragraphs = [item.text for item in Document(paths["docx"]).paragraphs]
            self.assertEqual("Созвон & план — Саммери", paragraphs[0])
            self.assertIn("## Итог", paragraphs)
            self.assertIn("## Риски", paragraphs)

    def test_long_cyrillic_title_keeps_markdown_filename_label(self) -> None:
        title = "я" * 120
        dialog = replace(self.dialog, title=title)

        with tempfile.TemporaryDirectory() as temp_dir:
            path = SummaryExporter().export_summary(
                dialog,
                self.summary,
                SummaryExportSettings(export_format="md"),
                Path(temp_dir),
                exported_at=self.exported_at,
            )

            self.assertTrue(path.name.endswith("_Саммери_20260812_143000.md"))
            self.assertLessEqual(len(path.name.encode("utf-8")), 255)
            self.assertEqual(
                f"# {title} — Саммери",
                path.read_text(encoding="utf-8").splitlines()[0],
            )

    def test_export_metadata_identifies_the_selected_version(self) -> None:
        metadata = summary_export_metadata(self.summary)

        self.assertEqual(
            (
                "Версия: #42 · 12.08.2026 14:25",
                "Модель: Qwen3 4B",
                "Исходных фраз: 12",
            ),
            metadata,
        )
        self.assertEqual("Созвон & план — Саммери", summary_export_title(self.dialog))

    def test_rejects_summary_from_another_dialog(self) -> None:
        wrong_dialog = DialogSummary(
            id=8,
            title="Другой",
            created_at=1,
            updated_at=1,
            utterance_count=0,
            last_utterance_at=None,
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(ValueError, "does not belong"):
                SummaryExporter().export_summary(
                    wrong_dialog,
                    self.summary,
                    SummaryExportSettings(),
                    Path(temp_dir),
                )

    def test_file_path_uses_collision_suffix_and_rejects_unknown_format(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir)
            first = summary_export_file_path(
                output_dir,
                "Созвон",
                "txt",
                self.exported_at,
            )
            first.write_text("exists", encoding="utf-8")
            second = summary_export_file_path(
                output_dir,
                "Созвон",
                "txt",
                self.exported_at,
            )

            self.assertEqual(
                "Созвон_Саммери_20260812_143000-2.txt",
                second.name,
            )
            with self.assertRaisesRegex(ValueError, "Unsupported"):
                summary_export_file_path(output_dir, "Созвон", "zip")

    def test_file_path_preserves_sanitized_short_titles(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            for title, stem in (("Созвон.", "Созвон._Саммери"), ("!?", "Саммери")):
                with self.subTest(title=title):
                    path = summary_export_file_path(
                        Path(temp_dir), title, "md", self.exported_at
                    )
                    self.assertEqual(f"{stem}_20260812_143000.md", path.name)


if __name__ == "__main__":
    unittest.main()
