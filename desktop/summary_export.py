from __future__ import annotations

import csv
import html
from datetime import datetime
from pathlib import Path

from .chat_export import FORMAT_EXTENSIONS, export_file_path
from .models import DialogSummary, DialogSummaryResult
from .settings import SummaryExportSettings


SUMMARY_EXPORT_TITLE = "Саммери"


class SummaryExporter:
    def export_summary(
        self,
        dialog: DialogSummary,
        summary: DialogSummaryResult,
        settings: SummaryExportSettings,
        output_dir: Path,
        exported_at: datetime | None = None,
    ) -> Path:
        if summary.dialog_id != dialog.id:
            raise ValueError("Summary does not belong to the selected dialog.")
        summary_text = summary.summary_text.strip()
        if not summary_text:
            raise ValueError("Summary text cannot be empty.")

        output_dir.mkdir(parents=True, exist_ok=True)
        normalized_settings = settings.normalized()
        path = summary_export_file_path(
            output_dir,
            dialog.title,
            normalized_settings.export_format,
            exported_at=exported_at,
        )
        title = summary_export_title(dialog)
        writer = {
            "txt": _write_txt,
            "md": _write_md,
            "html": _write_html,
            "csv": _write_csv,
            "pdf": _write_pdf,
            "docx": _write_docx,
        }[normalized_settings.export_format]
        writer(path, title, summary, summary_text)
        return path


def summary_export_title(dialog: DialogSummary) -> str:
    return f"{dialog.title} — {SUMMARY_EXPORT_TITLE}"


def summary_export_file_path(
    output_dir: Path,
    dialog_title: str,
    export_format: str,
    exported_at: datetime | None = None,
) -> Path:
    if export_format not in FORMAT_EXTENSIONS:
        raise ValueError(f"Unsupported summary export format: {export_format}")
    return export_file_path(
        output_dir,
        dialog_title,
        export_format,
        exported_at=exported_at,
        title_suffix=f"_{SUMMARY_EXPORT_TITLE}",
    )


def summary_export_metadata(summary: DialogSummaryResult) -> tuple[str, ...]:
    completed = datetime.fromtimestamp(summary.completed_at).strftime("%d.%m.%Y %H:%M")
    return (
        f"Версия: #{summary.id} · {completed}",
        f"Модель: {summary.model_label}",
        f"Исходных фраз: {summary.source_utterance_count}",
    )


def _write_txt(
    path: Path,
    title: str,
    summary: DialogSummaryResult,
    summary_text: str,
) -> None:
    lines = [title, *summary_export_metadata(summary), "", summary_text]
    _write_text(path, "\n".join(lines) + "\n")


def _write_md(
    path: Path,
    title: str,
    summary: DialogSummaryResult,
    summary_text: str,
) -> None:
    metadata = [f"- {item}" for item in summary_export_metadata(summary)]
    lines = [f"# {title}", "", *metadata, "", "---", "", summary_text]
    _write_text(path, "\n".join(lines) + "\n")


def _write_html(
    path: Path,
    title: str,
    summary: DialogSummaryResult,
    summary_text: str,
) -> None:
    escaped_title = html.escape(title)
    metadata = "\n".join(
        f"<li>{html.escape(item)}</li>" for item in summary_export_metadata(summary)
    )
    _write_text(
        path,
        (
            "<!doctype html>\n"
            "<html lang=\"ru\"><head><meta charset=\"utf-8\">"
            f"<title>{escaped_title}</title>"
            "<style>.summary{white-space:pre-wrap;font:inherit}</style>"
            "</head><body>"
            f"<h1>{escaped_title}</h1><ul>{metadata}</ul>"
            f"<pre class=\"summary\">{html.escape(summary_text)}</pre>"
            "</body></html>\n"
        ),
    )


def _write_csv(
    path: Path,
    title: str,
    summary: DialogSummaryResult,
    summary_text: str,
) -> None:
    del title, summary
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["summary"])
        writer.writerow([summary_text])


def _write_pdf(
    path: Path,
    title: str,
    summary: DialogSummaryResult,
    summary_text: str,
) -> None:
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.platypus import Paragraph, Preformatted, SimpleDocTemplate, Spacer
    except ImportError as exc:
        raise RuntimeError(
            "Missing dependency 'reportlab'. Install project dependencies first."
        ) from exc

    font_name = _register_pdf_font(pdfmetrics, TTFont)
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "PrettyListenerSummaryTitle",
        parent=styles["Title"],
        fontName=font_name,
        fontSize=16,
        leading=20,
    )
    metadata_style = ParagraphStyle(
        "PrettyListenerSummaryMetadata",
        parent=styles["BodyText"],
        fontName=font_name,
        fontSize=9,
        leading=12,
    )
    body_style = ParagraphStyle(
        "PrettyListenerSummaryBody",
        parent=styles["BodyText"],
        fontName=font_name,
        fontSize=10,
        leading=14,
    )
    story = [Paragraph(html.escape(title), title_style), Spacer(1, 8)]
    story.extend(
        Paragraph(html.escape(item), metadata_style)
        for item in summary_export_metadata(summary)
    )
    story.extend(
        [
            Spacer(1, 14),
            Preformatted(summary_text, body_style, maxLineLength=100),
        ]
    )
    SimpleDocTemplate(str(path), pagesize=A4).build(story)


def _write_docx(
    path: Path,
    title: str,
    summary: DialogSummaryResult,
    summary_text: str,
) -> None:
    try:
        from docx import Document
    except ImportError as exc:
        raise RuntimeError(
            "Missing dependency 'python-docx'. Install project dependencies first."
        ) from exc

    document = Document()
    document.add_heading(title, level=1)
    for item in summary_export_metadata(summary):
        document.add_paragraph(item)
    document.add_paragraph("")
    for line in summary_text.split("\n"):
        document.add_paragraph(line)
    document.save(path)


def _write_text(path: Path, value: str) -> None:
    path.write_text(value, encoding="utf-8")


def _register_pdf_font(pdfmetrics, TTFont) -> str:  # type: ignore[no-untyped-def]
    font_paths = (
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"),
        Path("/usr/share/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("C:/Windows/Fonts/arial.ttf"),
        Path("C:/Windows/Fonts/calibri.ttf"),
        Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
        Path("/Library/Fonts/Arial.ttf"),
    )
    for font_path in font_paths:
        if not font_path.exists():
            continue
        font_name = f"PrettyListenerSummarySans{abs(hash(font_path))}"
        try:
            pdfmetrics.registerFont(TTFont(font_name, str(font_path)))
            return font_name
        except Exception:
            continue
    return "Helvetica"
