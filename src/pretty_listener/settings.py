from __future__ import annotations

import json
import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .config import DEFAULT_MODEL_SIZE, MODEL_CHOICES, data_dir

DEVICE_AUTO = "auto"
DEVICE_CPU = "cpu"
DEVICE_CUDA = "cuda"
DEVICE_MODES = {DEVICE_AUTO, DEVICE_CPU, DEVICE_CUDA}
EXPORT_FORMATS = ("txt", "md", "html", "csv", "pdf", "docx")
EXPORT_TIME_FORMATS = ("iso", "ru", "unix", "none")
EXPORT_SPEAKER_MODES = ("name", "source", "name_source", "none")
DEFAULT_EXPORT_FORMAT = "txt"
DEFAULT_EXPORT_FORMATS = (DEFAULT_EXPORT_FORMAT,)
DEFAULT_EXPORT_TIME_FORMAT = "iso"
DEFAULT_EXPORT_SPEAKER_MODE = "name"


@dataclass(frozen=True)
class TranscriptionSettings:
    model_size: str = DEFAULT_MODEL_SIZE
    device_mode: str = DEVICE_AUTO
    device_index: int | None = None
    worker_limit: int | None = None

    def normalized(self) -> "TranscriptionSettings":
        model = self.model_size if self.model_size in MODEL_CHOICES else DEFAULT_MODEL_SIZE
        device_mode = self.device_mode if self.device_mode in DEVICE_MODES else DEVICE_AUTO
        device_index = _positive_int_or_none(self.device_index)
        worker_limit = _worker_limit_or_none(self.worker_limit)
        if device_mode != DEVICE_CUDA:
            device_index = None
        return replace(
            self,
            model_size=model,
            device_mode=device_mode,
            device_index=device_index,
            worker_limit=worker_limit,
        )


@dataclass(frozen=True)
class ChatExportSettings:
    export_format: str = DEFAULT_EXPORT_FORMAT
    time_format: str = DEFAULT_EXPORT_TIME_FORMAT
    speaker_mode: str = DEFAULT_EXPORT_SPEAKER_MODE
    export_formats: tuple[str, ...] | None = None

    def normalized(self) -> "ChatExportSettings":
        export_format = (
            self.export_format if self.export_format in EXPORT_FORMATS else DEFAULT_EXPORT_FORMAT
        )
        export_formats = _export_formats_or_default(self.export_formats, export_format)
        time_format = (
            self.time_format
            if self.time_format in EXPORT_TIME_FORMATS
            else DEFAULT_EXPORT_TIME_FORMAT
        )
        speaker_mode = (
            self.speaker_mode
            if self.speaker_mode in EXPORT_SPEAKER_MODES
            else DEFAULT_EXPORT_SPEAKER_MODE
        )
        return replace(
            self,
            export_format=export_formats[0],
            export_formats=export_formats,
            time_format=time_format,
            speaker_mode=speaker_mode,
        )


def settings_path() -> Path:
    return data_dir() / "settings.json"


def load_transcription_settings(path: Path | None = None) -> TranscriptionSettings:
    target = path or settings_path()
    raw = _read_settings_payload(target)
    return TranscriptionSettings(
        model_size=str(raw.get("model_size") or DEFAULT_MODEL_SIZE),
        device_mode=str(raw.get("device_mode") or DEVICE_AUTO),
        device_index=_positive_int_or_none(raw.get("device_index")),
        worker_limit=_worker_limit_or_none(raw.get("worker_limit")),
    ).normalized()


def load_chat_export_settings(path: Path | None = None) -> ChatExportSettings:
    target = path or settings_path()
    raw = _read_settings_payload(target)
    raw_formats = raw.get("export_formats")
    export_formats = (
        tuple(str(item) for item in raw_formats)
        if isinstance(raw_formats, list | tuple)
        else None
    )
    return ChatExportSettings(
        export_format=str(raw.get("export_format") or DEFAULT_EXPORT_FORMAT),
        export_formats=export_formats,
        time_format=str(raw.get("export_time_format") or DEFAULT_EXPORT_TIME_FORMAT),
        speaker_mode=str(raw.get("export_speaker_mode") or DEFAULT_EXPORT_SPEAKER_MODE),
    ).normalized()


def save_transcription_settings(
    settings: TranscriptionSettings,
    path: Path | None = None,
) -> None:
    normalized = settings.normalized()
    target = path or settings_path()
    payload = _read_settings_payload(target)
    payload.update(
        {
            "model_size": normalized.model_size,
            "device_mode": normalized.device_mode,
            "device_index": normalized.device_index,
            "worker_limit": normalized.worker_limit,
        }
    )
    _write_settings_payload(target, payload)


def save_chat_export_settings(
    settings: ChatExportSettings,
    path: Path | None = None,
) -> None:
    normalized = settings.normalized()
    target = path or settings_path()
    payload = _read_settings_payload(target)
    payload.update(
        {
            "export_format": normalized.export_format,
            "export_formats": list(
                normalized.export_formats or DEFAULT_EXPORT_FORMATS
            ),
            "export_time_format": normalized.time_format,
            "export_speaker_mode": normalized.speaker_mode,
        }
    )
    _write_settings_payload(target, payload)


def _read_settings_payload(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _write_settings_payload(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )


def cpu_worker_limit() -> int:
    return max(1, os.cpu_count() or 1)


def _positive_int_or_none(value: object) -> int | None:
    try:
        parsed = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def _worker_limit_or_none(value: object) -> int | None:
    try:
        parsed = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if parsed <= 0:
        return None
    return min(parsed, cpu_worker_limit())


def _export_formats_or_default(
    value: tuple[str, ...] | None,
    fallback: str,
) -> tuple[str, ...]:
    raw_formats = value if value is not None else (fallback,)
    formats: list[str] = []
    for item in raw_formats:
        export_format = str(item)
        if export_format not in EXPORT_FORMATS or export_format in formats:
            continue
        formats.append(export_format)
    if not formats:
        default = fallback if fallback in EXPORT_FORMATS else DEFAULT_EXPORT_FORMAT
        formats.append(default)
    return tuple(formats)
