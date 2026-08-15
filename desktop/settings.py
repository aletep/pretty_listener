from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .config import (
    DEFAULT_LIVE_MODEL_SIZE,
    DEFAULT_MODEL_SIZE,
    LIVE_MODEL_CHOICES,
    MODEL_CHOICES,
    data_dir,
)
from .summary import (
    SUMMARY_BACKEND_AUTO,
    SUMMARY_BACKENDS,
    DEFAULT_SUMMARY_API_PROVIDER,
    SUMMARY_MODEL_AUTO,
    SUMMARY_CONTEXT_TOKENS,
    SummaryApiProfile,
    normalize_summary_context_tokens,
    summary_api_default_profiles,
    summary_api_profile_from_mapping,
    summary_api_provider_by_id,
    summary_model_by_name,
)

DEVICE_AUTO = "auto"
DEVICE_CPU = "cpu"
DEVICE_CUDA = "cuda"
DEVICE_METAL = "metal"
DEVICE_MODES = {DEVICE_AUTO, DEVICE_CPU, DEVICE_CUDA, DEVICE_METAL}
EXPORT_FORMATS = ("txt", "md", "html", "csv", "pdf", "docx")
EXPORT_TIME_FORMATS = ("iso", "ru", "unix", "none")
EXPORT_SPEAKER_MODES = ("name", "source", "name_source", "none")
DEFAULT_EXPORT_FORMAT = "txt"
DEFAULT_EXPORT_FORMATS = (DEFAULT_EXPORT_FORMAT,)
DEFAULT_SUMMARY_EXPORT_FORMAT = "txt"
DEFAULT_SUMMARY_EXPORT_FORMATS = (DEFAULT_SUMMARY_EXPORT_FORMAT,)
DEFAULT_EXPORT_TIME_FORMAT = "iso"
DEFAULT_EXPORT_SPEAKER_MODE = "name"
HF_ROUTE_MODES = ("auto", "proxy", "direct")
HF_DOWNLOAD_PROFILES = ("maximum", "balanced", "stable")
DEFAULT_HF_ROUTE_MODE = "auto"
DEFAULT_HF_DOWNLOAD_PROFILE = "maximum"
DEFAULT_DIALOG_SIDEBAR_WIDTH = 300
MIN_DIALOG_SIDEBAR_WIDTH = 300
MAX_STORED_DIALOG_SIDEBAR_WIDTH = 2_000
THEME_SYSTEM = "system"
THEME_WHITE = "white"
THEME_BLUE = "blue"
THEME_BLACK = "black"
THEME_MODES = (THEME_SYSTEM, THEME_WHITE, THEME_BLUE, THEME_BLACK)
LANGUAGE_SYSTEM = "system"
LANGUAGE_RUSSIAN = "ru"
LANGUAGE_ENGLISH = "en"
LANGUAGE_GERMAN = "de"
LANGUAGE_FRENCH = "fr"
LANGUAGE_ITALIAN = "it"
LANGUAGE_SPANISH = "es"
LANGUAGE_PORTUGUESE = "pt"
LANGUAGE_MODES = (
    LANGUAGE_SYSTEM,
    LANGUAGE_RUSSIAN,
    LANGUAGE_ENGLISH,
    LANGUAGE_GERMAN,
    LANGUAGE_FRENCH,
    LANGUAGE_ITALIAN,
    LANGUAGE_SPANISH,
    LANGUAGE_PORTUGUESE,
)
DIARIZATION_COMMUNITY = "community"
DIARIZATION_LEGACY = "legacy"
DIARIZATION_BACKENDS = (DIARIZATION_COMMUNITY, DIARIZATION_LEGACY)
PROCESSING_LOCAL = "local"
PROCESSING_CLOUD = "cloud"
PROCESSING_LOCATIONS = (PROCESSING_LOCAL, PROCESSING_CLOUD)


@dataclass(frozen=True)
class TranscriptionSettings:
    model_size: str = DEFAULT_MODEL_SIZE
    live_model_size: str = DEFAULT_LIVE_MODEL_SIZE
    device_mode: str = DEVICE_AUTO
    device_index: int | None = None
    worker_limit: int | None = None
    diarization_backend: str = DIARIZATION_COMMUNITY

    def normalized(self) -> "TranscriptionSettings":
        model = self.model_size if self.model_size in MODEL_CHOICES else DEFAULT_MODEL_SIZE
        live_model = (
            self.live_model_size
            if self.live_model_size in LIVE_MODEL_CHOICES
            else DEFAULT_LIVE_MODEL_SIZE
        )
        device_mode = self.device_mode if self.device_mode in DEVICE_MODES else DEVICE_AUTO
        device_index = _positive_int_or_none(self.device_index)
        worker_limit = _worker_limit_or_none(self.worker_limit)
        diarization_backend = (
            self.diarization_backend
            if self.diarization_backend in DIARIZATION_BACKENDS
            else DIARIZATION_COMMUNITY
        )
        if device_mode != DEVICE_CUDA:
            device_index = None
        return replace(
            self,
            model_size=model,
            live_model_size=live_model,
            device_mode=device_mode,
            device_index=device_index,
            worker_limit=worker_limit,
            diarization_backend=diarization_backend,
        )


@dataclass(frozen=True)
class ModelDownloadSettings:
    route_mode: str = DEFAULT_HF_ROUTE_MODE
    profile: str = DEFAULT_HF_DOWNLOAD_PROFILE

    def normalized(self) -> "ModelDownloadSettings":
        route_mode = (
            self.route_mode if self.route_mode in HF_ROUTE_MODES else DEFAULT_HF_ROUTE_MODE
        )
        profile = (
            self.profile
            if self.profile in HF_DOWNLOAD_PROFILES
            else DEFAULT_HF_DOWNLOAD_PROFILE
        )
        return replace(self, route_mode=route_mode, profile=profile)


@dataclass(frozen=True)
class UiSettings:
    dialog_sidebar_width: int = DEFAULT_DIALOG_SIDEBAR_WIDTH
    theme_mode: str = THEME_SYSTEM
    language_mode: str = LANGUAGE_SYSTEM

    def normalized(self) -> "UiSettings":
        return replace(
            self,
            dialog_sidebar_width=_dialog_sidebar_width(self.dialog_sidebar_width),
            theme_mode=(
                self.theme_mode if self.theme_mode in THEME_MODES else THEME_SYSTEM
            ),
            language_mode=(
                self.language_mode
                if self.language_mode in LANGUAGE_MODES
                else LANGUAGE_SYSTEM
            ),
        )


@dataclass(frozen=True)
class ProcessingSettings:
    location: str = PROCESSING_LOCAL

    def normalized(self) -> "ProcessingSettings":
        location = (
            self.location
            if self.location in PROCESSING_LOCATIONS
            else PROCESSING_LOCAL
        )
        return replace(self, location=location)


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


@dataclass(frozen=True)
class SummaryExportSettings:
    export_format: str = DEFAULT_SUMMARY_EXPORT_FORMAT
    export_formats: tuple[str, ...] | None = None

    def normalized(self) -> "SummaryExportSettings":
        export_format = (
            self.export_format
            if self.export_format in EXPORT_FORMATS
            else DEFAULT_SUMMARY_EXPORT_FORMAT
        )
        export_formats = _export_formats_or_default(
            self.export_formats,
            export_format,
        )
        return replace(
            self,
            export_format=export_formats[0],
            export_formats=export_formats,
        )


@dataclass(frozen=True)
class SummarySettings:
    backend: str = SUMMARY_BACKEND_AUTO
    model_name: str = SUMMARY_MODEL_AUTO
    device_mode: str = DEVICE_AUTO
    device_index: int | None = None
    local_gguf_path: str | None = None
    api_provider: str = DEFAULT_SUMMARY_API_PROVIDER
    api_profiles: dict[str, SummaryApiProfile] | None = None
    context_tokens: int = SUMMARY_CONTEXT_TOKENS

    def normalized(self) -> "SummarySettings":
        backend = self.backend if self.backend in SUMMARY_BACKENDS else SUMMARY_BACKEND_AUTO
        raw_model_name = (self.model_name or SUMMARY_MODEL_AUTO).strip()
        model_name = (
            SUMMARY_MODEL_AUTO
            if raw_model_name in {SUMMARY_MODEL_AUTO, "none", ""}
            else summary_model_by_name(raw_model_name).name
        )
        device_mode = self.device_mode if self.device_mode in DEVICE_MODES else DEVICE_AUTO
        device_index = _positive_int_or_none(self.device_index)
        if device_mode != DEVICE_CUDA:
            device_index = None
        local_gguf_path = _gguf_path_or_none(self.local_gguf_path)
        api_provider = summary_api_provider_by_id(self.api_provider).provider_id
        api_profiles = _summary_api_profiles_or_default(self.api_profiles)
        context_tokens = normalize_summary_context_tokens(self.context_tokens)
        return replace(
            self,
            backend=backend,
            model_name=model_name,
            device_mode=device_mode,
            device_index=device_index,
            local_gguf_path=local_gguf_path,
            api_provider=api_provider,
            api_profiles=api_profiles,
            context_tokens=context_tokens,
        )

    def active_api_profile(self) -> SummaryApiProfile:
        normalized = self.normalized()
        profiles = normalized.api_profiles or summary_api_default_profiles()
        return profiles.get(
            normalized.api_provider,
            summary_api_default_profiles()[normalized.api_provider],
        ).normalized()


def settings_path() -> Path:
    return data_dir() / "settings.json"


def load_transcription_settings(path: Path | None = None) -> TranscriptionSettings:
    target = path or settings_path()
    raw = _read_settings_payload(target)
    return TranscriptionSettings(
        model_size=str(raw.get("model_size") or DEFAULT_MODEL_SIZE),
        live_model_size=str(
            raw.get("live_model_size") or DEFAULT_LIVE_MODEL_SIZE
        ),
        device_mode=str(raw.get("device_mode") or DEVICE_AUTO),
        device_index=_positive_int_or_none(raw.get("device_index")),
        worker_limit=_worker_limit_or_none(raw.get("worker_limit")),
        diarization_backend=str(
            raw.get("diarization_backend") or DIARIZATION_COMMUNITY
        ),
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


def load_summary_export_settings(path: Path | None = None) -> SummaryExportSettings:
    target = path or settings_path()
    raw = _read_settings_payload(target)
    raw_formats = raw.get("summary_export_formats")
    export_formats = (
        tuple(str(item) for item in raw_formats)
        if isinstance(raw_formats, list | tuple)
        else None
    )
    return SummaryExportSettings(
        export_format=str(
            raw.get("summary_export_format") or DEFAULT_SUMMARY_EXPORT_FORMAT
        ),
        export_formats=export_formats,
    ).normalized()


def load_model_download_settings(path: Path | None = None) -> ModelDownloadSettings:
    target = path or settings_path()
    raw = _read_settings_payload(target)
    return ModelDownloadSettings(
        route_mode=str(raw.get("hf_route_mode") or DEFAULT_HF_ROUTE_MODE),
        profile=str(raw.get("hf_download_profile") or DEFAULT_HF_DOWNLOAD_PROFILE),
    ).normalized()


def load_summary_settings(path: Path | None = None) -> SummarySettings:
    target = path or settings_path()
    raw = _read_settings_payload(target)
    raw_profiles = raw.get("summary_api_profiles")
    api_profiles = (
        _summary_api_profiles_from_payload(raw_profiles)
        if isinstance(raw_profiles, dict)
        else None
    )
    return SummarySettings(
        backend=str(raw.get("summary_backend") or SUMMARY_BACKEND_AUTO),
        model_name=str(raw.get("summary_model_name") or SUMMARY_MODEL_AUTO),
        device_mode=str(raw.get("summary_device_mode") or DEVICE_AUTO),
        device_index=_positive_int_or_none(raw.get("summary_device_index")),
        local_gguf_path=_gguf_path_or_none(raw.get("summary_local_gguf_path")),
        api_provider=str(raw.get("summary_api_provider") or DEFAULT_SUMMARY_API_PROVIDER),
        api_profiles=api_profiles,
        context_tokens=normalize_summary_context_tokens(
            raw.get("summary_context_tokens", SUMMARY_CONTEXT_TOKENS)
        ),
    ).normalized()


def load_ui_settings(path: Path | None = None) -> UiSettings:
    target = path or settings_path()
    raw = _read_settings_payload(target)
    return UiSettings(
        dialog_sidebar_width=_dialog_sidebar_width(
            raw.get("dialog_sidebar_width", DEFAULT_DIALOG_SIDEBAR_WIDTH)
        ),
        theme_mode=str(raw.get("theme_mode") or THEME_SYSTEM),
        language_mode=str(raw.get("language_mode") or LANGUAGE_SYSTEM),
    ).normalized()


def load_processing_settings(path: Path | None = None) -> ProcessingSettings:
    target = path or settings_path()
    raw = _read_settings_payload(target)
    return ProcessingSettings(
        location=str(raw.get("processing_location") or PROCESSING_LOCAL),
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
            "live_model_size": normalized.live_model_size,
            "device_mode": normalized.device_mode,
            "device_index": normalized.device_index,
            "worker_limit": normalized.worker_limit,
            "diarization_backend": normalized.diarization_backend,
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


def save_summary_export_settings(
    settings: SummaryExportSettings,
    path: Path | None = None,
) -> None:
    normalized = settings.normalized()
    target = path or settings_path()
    payload = _read_settings_payload(target)
    payload.update(
        {
            "summary_export_format": normalized.export_format,
            "summary_export_formats": list(
                normalized.export_formats or DEFAULT_SUMMARY_EXPORT_FORMATS
            ),
        }
    )
    _write_settings_payload(target, payload)


def save_model_download_settings(
    settings: ModelDownloadSettings,
    path: Path | None = None,
) -> None:
    normalized = settings.normalized()
    target = path or settings_path()
    payload = _read_settings_payload(target)
    payload.update(
        {
            "hf_route_mode": normalized.route_mode,
            "hf_download_profile": normalized.profile,
        }
    )
    _write_settings_payload(target, payload)


def save_summary_settings(
    settings: SummarySettings,
    path: Path | None = None,
) -> None:
    normalized = settings.normalized()
    target = path or settings_path()
    payload = _read_settings_payload(target)
    payload.update(
        {
            "summary_model_name": normalized.model_name,
            "summary_backend": normalized.backend,
            "summary_device_mode": normalized.device_mode,
            "summary_device_index": normalized.device_index,
            "summary_local_gguf_path": normalized.local_gguf_path,
            "summary_api_provider": normalized.api_provider,
            "summary_context_tokens": normalized.context_tokens,
            "summary_api_profiles": {
                provider: profile.to_json()
                for provider, profile in (
                    normalized.api_profiles or summary_api_default_profiles()
                ).items()
            },
        }
    )
    _write_settings_payload(target, payload)


def save_ui_settings(
    settings: UiSettings,
    path: Path | None = None,
) -> None:
    normalized = settings.normalized()
    target = path or settings_path()
    payload = _read_settings_payload(target)
    payload["dialog_sidebar_width"] = normalized.dialog_sidebar_width
    payload["theme_mode"] = normalized.theme_mode
    payload["language_mode"] = normalized.language_mode
    _write_settings_payload(target, payload)


def save_processing_settings(
    settings: ProcessingSettings,
    path: Path | None = None,
) -> None:
    normalized = settings.normalized()
    target = path or settings_path()
    payload = _read_settings_payload(target)
    payload["processing_location"] = normalized.location
    _write_settings_payload(target, payload)


def _read_settings_payload(path: Path) -> dict[str, Any]:
    try:
        _restrict_settings_permissions(path)
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _write_settings_payload(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        _restrict_settings_permissions(temporary_path)
        os.replace(temporary_path, path)
        _restrict_settings_permissions(path)
    except Exception:
        try:
            temporary_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _restrict_settings_permissions(path: Path) -> None:
    try:
        path.chmod(0o600)
    except (FileNotFoundError, OSError):
        # Windows ACLs and read-only files can reject POSIX-style chmod.
        pass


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


def _dialog_sidebar_width(value: object) -> int:
    try:
        parsed = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return DEFAULT_DIALOG_SIDEBAR_WIDTH
    return max(
        MIN_DIALOG_SIDEBAR_WIDTH,
        min(parsed, MAX_STORED_DIALOG_SIDEBAR_WIDTH),
    )


def _gguf_path_or_none(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if Path(text).suffix.lower() != ".gguf":
        return None
    return text


def _summary_api_profiles_from_payload(
    payload: dict[str, object],
) -> dict[str, SummaryApiProfile]:
    profiles = summary_api_default_profiles()
    for provider_id, raw_profile in payload.items():
        provider = summary_api_provider_by_id(str(provider_id)).provider_id
        profiles[provider] = summary_api_profile_from_mapping(provider, raw_profile)
    return profiles


def _summary_api_profiles_or_default(
    value: dict[str, SummaryApiProfile] | None,
) -> dict[str, SummaryApiProfile]:
    profiles = summary_api_default_profiles()
    if not value:
        return profiles
    for provider_id, profile in value.items():
        provider = summary_api_provider_by_id(provider_id).provider_id
        if isinstance(profile, SummaryApiProfile):
            profiles[provider] = profile.normalized()
        elif isinstance(profile, dict):
            profiles[provider] = summary_api_profile_from_mapping(provider, profile)
    return profiles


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
