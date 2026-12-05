from __future__ import annotations

import csv
import html
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable

from .models import DialogSummary, Utterance
from .settings import ChatExportSettings

MAX_FILENAME_BYTES = 255
FORMAT_EXTENSIONS = {
    "txt": ".txt",
    "md": ".md",
    "html": ".html",
    "csv": ".csv",
    "pdf": ".pdf",
    "docx": ".docx",
}


@dataclass(frozen=True)
class ExportRow:
    timestamp: str
    speaker: str
    text: str

    @property
    def line(self) -> str:
        return " / ".join(
            part for part in (self.timestamp, self.speaker, self.text) if part
        )


class ChatExporter:
    def export_dialog(
        self,
        dialog: DialogSummary,
        utterances: Iterable[Utterance],
        settings: ChatExportSettings,
        output_dir: Path,
        exported_at: datetime | None = None,
    ) -> Path:
        output_dir.mkdir(parents=True, exist_ok=True)
        normalized_settings = settings.normalized()
        rows = [
            format_export_row(utterance, normalized_settings)
            for utterance in utterances
        ]
        path = export_file_path(
            output_dir,
            dialog.title,
            normalized_settings.export_format,
            exported_at=exported_at,
        )
        writer = {
            "txt": _write_txt,
            "md": _write_md,
            "html": _write_html,
            "csv": _write_csv,
            "pdf": _write_pdf,
            "docx": _write_docx,
        }[normalized_settings.export_format]
        writer(path, dialog, rows)
        return path


def format_export_row(
    utterance: Utterance,
    settings: ChatExportSettings,
) -> ExportRow:
    normalized_settings = settings.normalized()
    return ExportRow(
        timestamp=format_timestamp(utterance.started_at, normalized_settings.time_format),
        speaker=format_speaker(utterance, normalized_settings.speaker_mode),
        text=normalize_text(utterance.text),
    )


def format_timestamp(started_at: float, time_format: str) -> str:
    if time_format == "none":
        return ""
    if time_format == "unix":
        return str(round(started_at, 3))
    dt = datetime.fromtimestamp(started_at)
    if time_format == "ru":
        return dt.strftime("%d.%m.%Y %H:%M")
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def format_speaker(utterance: Utterance, speaker_mode: str) -> str:
    if speaker_mode == "none":
        return ""
    source_name = "Я" if utterance.source == "self" else "Собеседник"
    if speaker_mode == "source":
        return source_name
    if utterance.source == "self":
        name = "Я"
    else:
        name = utterance.speaker_display_name or "Собеседник"
    if speaker_mode == "name_source":
        return f"{name} ({utterance.source})"
    return name


def normalize_text(text: str) -> str:
    return " ".join(text.split())


def safe_filename(value: str) -> str:
    clean = re.sub(r"[^\w.\-]+", "_", value.strip(), flags=re.UNICODE)
    clean = re.sub(r"_+", "_", clean).strip("._")
    return clean or "dialog"


def export_file_path(
    output_dir: Path,
    dialog_title: str,
    export_format: str,
    exported_at: datetime | None = None,
    *,
    title_suffix: str = "",
) -> Path:
    exported_at = exported_at or datetime.now()
    extension = FORMAT_EXTENSIONS[export_format]
    title_suffix = f"_{safe_filename(title_suffix)}" if title_suffix else ""
    stem = safe_filename(f"{dialog_title}{title_suffix}")
    # Sanitization strips the leading underscore when only the label remains.
    if stem == title_suffix.lstrip("_"):
        title_suffix = stem
    title_bytes = stem.removesuffix(title_suffix).encode("utf-8")
    dated_suffix = f"{title_suffix}_{exported_at:%Y%m%d_%H%M%S}"

    index = 1
    while True:
        collision_suffix = f"-{index}" if index > 1 else ""
        suffix = f"{dated_suffix}{collision_suffix}{extension}"
        title_budget = MAX_FILENAME_BYTES - len(suffix.encode("utf-8"))
        if title_budget < 0:
            raise ValueError("Export filename suffix exceeds the byte limit.")
        title = title_bytes[:title_budget].decode("utf-8", errors="ignore")
        candidate = output_dir / f"{title}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1


def _write_txt(path: Path, dialog: DialogSummary, rows: list[ExportRow]) -> None:
    _write_text(path, "\n".join(row.line for row in rows) + ("\n" if rows else ""))


def _write_md(path: Path, dialog: DialogSummary, rows: list[ExportRow]) -> None:
    lines = [f"# {dialog.title}", ""]
    lines.extend(row.line for row in rows)
    _write_text(path, "\n".join(lines) + "\n")


def _write_html(path: Path, dialog: DialogSummary, rows: list[ExportRow]) -> None:
    escaped_title = html.escape(dialog.title)
    body = "\n".join(
        f"<p>{html.escape(row.line)}</p>"
        for row in rows
    )
    _write_text(
        path,
        (
            "<!doctype html>\n"
            "<html lang=\"ru\"><head><meta charset=\"utf-8\">"
            f"<title>{escaped_title}</title></head><body>"
            f"<h1>{escaped_title}</h1>\n{body}\n</body></html>\n"
        ),
    )


def _write_csv(path: Path, dialog: DialogSummary, rows: list[ExportRow]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        columns = _csv_columns(rows)
        writer.writerow([header for header, _ in columns])
        for row in rows:
            writer.writerow([getter(row) for _, getter in columns])


def _csv_columns(rows: list[ExportRow]):  # type: ignore[no-untyped-def]
    columns = []
    if any(row.timestamp for row in rows):
        columns.append(("datetime", lambda row: row.timestamp))
    if any(row.speaker for row in rows):
        columns.append(("speaker", lambda row: row.speaker))
    columns.append(("text", lambda row: row.text))
    return columns


def _write_pdf(path: Path, dialog: DialogSummary, rows: list[ExportRow]) -> None:
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
    except ImportError as exc:
        raise RuntimeError(
            "Missing dependency 'reportlab'. Install project dependencies first."
        ) from exc

    font_name = _register_pdf_font(pdfmetrics, TTFont)
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "PrettyListenerTitle",
        parent=styles["Title"],
        fontName=font_name,
        fontSize=16,
        leading=20,
    )
    row_style = ParagraphStyle(
        "PrettyListenerRow",
        parent=styles["BodyText"],
        fontName=font_name,
        fontSize=10,
        leading=14,
    )
    document = SimpleDocTemplate(str(path), pagesize=A4)
    story = [Paragraph(html.escape(dialog.title), title_style), Spacer(1, 12)]
    story.extend(Paragraph(html.escape(row.line), row_style) for row in rows)
    document.build(story)


def _write_docx(path: Path, dialog: DialogSummary, rows: list[ExportRow]) -> None:
    try:
        from docx import Document
    except ImportError as exc:
        raise RuntimeError(
            "Missing dependency 'python-docx'. Install project dependencies first."
        ) from exc

    document = Document()
    document.add_heading(dialog.title, level=1)
    for row in rows:
        document.add_paragraph(row.line)
    document.save(path)


def _write_text(path: Path, value: str) -> None:
    path.write_text(value, encoding="utf-8")


def _register_pdf_font(pdfmetrics, TTFont) -> str:  # type: ignore[no-untyped-def]
    font_paths = [
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"),
        Path("/usr/share/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ]
    for font_path in font_paths:
        if not font_path.exists():
            continue
        font_name = f"PrettyListenerSans{abs(hash(font_path))}"
        try:
            pdfmetrics.registerFont(TTFont(font_name, str(font_path)))
            return font_name
        except Exception:
            continue
    return "Helvetica"
