from __future__ import annotations

import concurrent.futures
import html
import os
import threading
import time
import uuid
from collections import deque
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Callable, Literal

from . import __version__
from .auth import AuthError, OidcAuthClient
from .audio import (
    AudioBackend,
    CaptureDeviceSelection,
    create_audio_backend,
    select_capture_devices,
)
from .chat_model import ChatTranscript, alignment_for_source
from .chat_export import ChatExporter
from .cloud import CloudApiClient, CloudConfig, CloudConfigError
from .cloud_processing import CloudProcessingService
from .summary_export import SummaryExporter
from .community_diarization import COMMUNITY_BACKEND
from .config import (
    ACTIVITY_IDLE_SECONDS,
    APP_NAME,
    DEFAULT_LIVE_MODEL_SIZE,
    DEFAULT_MODEL_SIZE,
    MODEL_CHOICES,
    TRANSCRIPTION_BACKEND_NEMO_SPEECH,
    TRANSCRIPTION_MODEL_SPECS,
    available_memory_mb,
    database_path,
    transcription_submit_memory_required_mb,
    transcription_model_download_mb,
    transcription_model_memory_mb,
    transcription_model_spec,
    transcription_worker_count,
    unsafe_transcription_workers_allowed,
)
from .diagnostics import get_logger
from .i18n import InterfaceTranslator, resolve_interface_language
from .model_download import (
    DownloadCancelled,
    ModelDownloadProgress,
    ModelDownloadResult,
    ModelDownloadService,
)
from .parakeet_install import (
    ParakeetRuntime,
    ParakeetRuntimeUnavailable,
    install_parakeet_runtime,
    resolve_parakeet_runtime,
    verify_parakeet_install,
)
from .media_import import (
    AudioExtractionPlan,
    AudioStreamInfo,
    MediaFileAnalysis,
    MediaImportService,
    discover_media_files,
    media_filter,
    missing_media_tools,
    plan_audio_extractions,
    preferred_audio_stream,
    probe_media_audio_streams,
    probe_media_duration_seconds,
)
from .live_session import (
    BoundedLiveBatchScheduler,
    LiveBatchEnvelope,
    LiveEchoGuard,
    LiveSession,
    LiveSessionState,
)
from .models import (
    ActivityUpdate,
    AudioBatch,
    ModelLoadProgress,
    ProcessingProgress,
    Source,
    SpeakerAssignmentPlan,
    SpeakerTurn,
    TranscribedTurnResult,
    TranscriptionResult,
    Utterance,
)
from .speaker_turns import SpeakerTurnCoalescer, split_long_turns
from .settings import (
    PROCESSING_CLOUD,
    PROCESSING_LOCAL,
    DIARIZATION_COMMUNITY,
    DIARIZATION_LEGACY,
    ChatExportSettings,
    SummaryExportSettings,
    DEVICE_AUTO,
    DEVICE_CPU,
    DEVICE_CUDA,
    DEVICE_METAL,
    ModelDownloadSettings,
    ProcessingSettings,
    SummarySettings,
    TranscriptionSettings,
    MIN_DIALOG_SIDEBAR_WIDTH,
    LANGUAGE_ENGLISH,
    LANGUAGE_FRENCH,
    LANGUAGE_GERMAN,
    LANGUAGE_ITALIAN,
    LANGUAGE_PORTUGUESE,
    LANGUAGE_RUSSIAN,
    LANGUAGE_SPANISH,
    LANGUAGE_SYSTEM,
    THEME_BLACK,
    THEME_BLUE,
    THEME_SYSTEM,
    THEME_WHITE,
    cpu_worker_limit,
    load_chat_export_settings,
    load_summary_export_settings,
    load_model_download_settings,
    load_processing_settings,
    load_summary_settings,
    load_transcription_settings,
    load_ui_settings,
    save_chat_export_settings,
    save_summary_export_settings,
    save_model_download_settings,
    save_processing_settings,
    save_summary_settings,
    save_transcription_settings,
    save_ui_settings,
)
from .storage import RevisionConflictError, TranscriptRepository
from .runtime import app_icon_path, build_capabilities
from .summary import (
    BuiltinGgufSummaryService,
    DialogSummaryService,
    OllamaService,
    OpenAICompatibleSummaryService,
    SUMMARY_BACKEND_AUTO,
    SUMMARY_BACKEND_API,
    SUMMARY_BACKEND_BUILTIN_GGUF,
    SUMMARY_BACKEND_OLLAMA,
    SUMMARY_MAX_CONTEXT_TOKENS,
    SUMMARY_MIN_CONTEXT_TOKENS,
    SUMMARY_PROMPT_VERSION,
    SUMMARY_MODEL_AUTO,
    SummaryApiProfile,
    SummaryModelSpec,
    SummaryProgress,
    estimate_summary_hardware,
    ollama_command_available,
    ollama_is_available,
    ollama_options_for_device,
    ollama_service_available,
    recommend_summary_model,
    resolve_summary_backend,
    summary_api_model_spec,
    summary_api_provider_by_id,
    summary_api_provider_specs,
    summary_context_policy,
    summary_model_by_name,
    summary_model_manual_download_url,
    summary_model_ollama_tag,
    summary_model_is_selected,
    summary_model_specs,
)
from .transcription import (
    MAX_ATTRIBUTED_MEDIA_SECONDS,
    TranscriptionService,
    WhisperRuntime,
    list_nvidia_devices,
    list_whisper_devices,
    parakeet_runtime_descriptor,
    resolve_whisper_runtime,
    should_use_attributed_chunks,
    should_use_attributed_media,
    turns_to_assignment_results,
    whisper_model_cached_path,
    whisper_model_download_request,
    whisper_model_is_cached,
)

ATTRIBUTED_CHUNKS_ENABLED = False
LIVE_DRAIN_STALL_TIMEOUT_MS = 180_000
TERMINAL_PROCESSING_JOB_HISTORY = 4_096


def _import_qt():
    try:
        from PySide6.QtCore import QEvent, QLocale, QObject, Qt, QTimer, Signal, Slot
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices, QIcon, QKeySequence, QShortcut
        from PySide6.QtWidgets import (
            QAbstractItemView,
            QApplication,
            QCheckBox,
            QComboBox,
            QDialog,
            QDialogButtonBox,
            QFileDialog,
            QFormLayout,
            QHBoxLayout,
            QInputDialog,
            QLabel,
            QLineEdit,
            QListWidget,
            QListWidgetItem,
            QMainWindow,
            QMessageBox,
            QPlainTextEdit,
            QProgressBar,
            QPushButton,
            QScrollArea,
            QSizePolicy,
            QSpinBox,
            QSplitter,
            QTableWidget,
            QTableWidgetItem,
            QTabWidget,
            QVBoxLayout,
            QWidget,
        )
    except ImportError as exc:
        raise RuntimeError(
            "Missing dependency 'PySide6'. Install the project dependencies first."
        ) from exc
    return {
        "QEvent": QEvent,
        "QLocale": QLocale,
        "QObject": QObject,
        "Qt": Qt,
        "QTimer": QTimer,
        "QUrl": QUrl,
        "QDesktopServices": QDesktopServices,
        "QIcon": QIcon,
        "QKeySequence": QKeySequence,
        "QShortcut": QShortcut,
        "Signal": Signal,
        "Slot": Slot,
        "QAbstractItemView": QAbstractItemView,
        "QApplication": QApplication,
        "QCheckBox": QCheckBox,
        "QComboBox": QComboBox,
        "QDialog": QDialog,
        "QDialogButtonBox": QDialogButtonBox,
        "QFileDialog": QFileDialog,
        "QFormLayout": QFormLayout,
        "QHBoxLayout": QHBoxLayout,
        "QInputDialog": QInputDialog,
        "QLabel": QLabel,
        "QLineEdit": QLineEdit,
        "QListWidget": QListWidget,
        "QListWidgetItem": QListWidgetItem,
        "QMainWindow": QMainWindow,
        "QMessageBox": QMessageBox,
        "QPlainTextEdit": QPlainTextEdit,
        "QProgressBar": QProgressBar,
        "QPushButton": QPushButton,
        "QScrollArea": QScrollArea,
        "QSizePolicy": QSizePolicy,
        "QSpinBox": QSpinBox,
        "QSplitter": QSplitter,
        "QTableWidget": QTableWidget,
        "QTableWidgetItem": QTableWidgetItem,
        "QTabWidget": QTabWidget,
        "QVBoxLayout": QVBoxLayout,
        "QWidget": QWidget,
    }


qt = _import_qt()
QEvent = qt["QEvent"]
QLocale = qt["QLocale"]
QObject = qt["QObject"]
Qt = qt["Qt"]
QTimer = qt["QTimer"]
QUrl = qt["QUrl"]
QDesktopServices = qt["QDesktopServices"]
QIcon = qt["QIcon"]
QKeySequence = qt["QKeySequence"]
QShortcut = qt["QShortcut"]
Signal = qt["Signal"]
Slot = qt["Slot"]
QAbstractItemView = qt["QAbstractItemView"]
QApplication = qt["QApplication"]
QCheckBox = qt["QCheckBox"]
QComboBox = qt["QComboBox"]
QDialog = qt["QDialog"]
QDialogButtonBox = qt["QDialogButtonBox"]
QFileDialog = qt["QFileDialog"]
QFormLayout = qt["QFormLayout"]
QHBoxLayout = qt["QHBoxLayout"]
QInputDialog = qt["QInputDialog"]
QLabel = qt["QLabel"]
QLineEdit = qt["QLineEdit"]
QListWidget = qt["QListWidget"]
QListWidgetItem = qt["QListWidgetItem"]
QMainWindow = qt["QMainWindow"]
QMessageBox = qt["QMessageBox"]
QPlainTextEdit = qt["QPlainTextEdit"]
QProgressBar = qt["QProgressBar"]
QPushButton = qt["QPushButton"]
QScrollArea = qt["QScrollArea"]
QSizePolicy = qt["QSizePolicy"]
QSpinBox = qt["QSpinBox"]
QSplitter = qt["QSplitter"]
QTableWidget = qt["QTableWidget"]
QTableWidgetItem = qt["QTableWidgetItem"]
QTabWidget = qt["QTabWidget"]
QVBoxLayout = qt["QVBoxLayout"]
QWidget = qt["QWidget"]

POPUP_MIN_WIDTH = 540
POPUP_MESSAGE_STYLE = (
    "QLabel{min-width: 360px; max-width: 560px;} "
    "QPushButton{min-width: 96px; padding: 8px 14px;}"
)
logger = get_logger()


class AppSignals(QObject):
    auth_completed = Signal(object)
    auth_failed = Signal(object)
    cloud_profile_loaded = Signal(object)
    cloud_profile_failed = Signal(object)
    cloud_transcription_ready = Signal(object)
    cloud_transcription_failed = Signal(object)
    batch_ready = Signal(object)
    activity_changed = Signal(object)
    transcription_ready = Signal(object)
    transcription_failed = Signal(str)
    live_analysis_ready = Signal(object)
    live_attributed_ready = Signal(object)
    live_capture_stopped = Signal(object)
    live_turn_ready = Signal(object)
    media_analysis_ready = Signal(object)
    media_turn_ready = Signal(object)
    media_turn_failed = Signal(object)
    media_import_ready = Signal(object)
    media_import_failed = Signal(object)
    model_load_ready = Signal(object)
    model_load_failed = Signal(object)
    model_load_progress = Signal(object)
    parakeet_install_ready = Signal(object)
    summary_ready = Signal(object)
    summary_failed = Signal(object)
    summary_progress = Signal(object)
    summary_model_ready = Signal(str)
    summary_model_failed = Signal(str)
    processing_failed = Signal(object)
    status_changed = Signal(str)


@dataclass(frozen=True)
class MediaImportQueueItem:
    media_path: Path
    relative_path: Path
    dialog_id: int
    duration_seconds: float | None = None
    job_id: str | None = None
    audio_plan: AudioExtractionPlan | None = None


@dataclass(frozen=True)
class MediaTurnQueueItem:
    media_item: MediaImportQueueItem
    turn: SpeakerTurn
    turn_index: int
    total_turns: int
    file_index: int
    mode: Literal["turn", "attributed_file", "attributed_chunks"] = "turn"
    attribution_turns: tuple[SpeakerTurn, ...] = ()


@dataclass
class MediaImportTelemetry:
    planned_turns: int = 0
    completed_turns: int = 0
    empty_turns: int = 0
    failed_turns: int = 0
    saved_turns: int = 0
    oom_events: int = 0
    max_reached_workers: int = 1
    stable_workers: int = 1


@dataclass(frozen=True)
class ChatSearchMatch:
    utterance_id: int
    start: int
    end: int


@dataclass
class EditSession:
    kind: Literal["summary", "utterance"]
    entity_id: int
    dialog_id: int
    revision: int
    original_text: str


def recognition_dialog_title(base_name: str, recognized_at: datetime | None = None) -> str:
    clean_name = base_name.strip() or "Импорт"
    stamp = (recognized_at or datetime.now()).strftime("%d.%m.%Y %H:%M")
    return f"{clean_name} · {stamp}"


def _localized_speaker_name(
    value: str,
    translate: Callable[[str], str],
) -> str:
    prefix = "Собеседник_"
    if value.startswith(prefix):
        return f"{translate('Собеседник')}_{value.removeprefix(prefix)}"
    return value


class Bubble(QWidget):
    def __init__(
        self,
        utterance: Utterance,
        translate: Callable[[str], str] | None = None,
        *,
        on_edit_requested: Callable[[int], None] | None = None,
        on_save_requested: Callable[[], None] | None = None,
        on_cancel_requested: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self.utterance = utterance
        translate = translate or (lambda value: value)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(4)

        who = translate("Я")
        if utterance.source != "self":
            who = _localized_speaker_name(
                utterance.speaker_display_name or translate("Собеседник"),
                translate,
            )
        stamp = datetime.fromtimestamp(utterance.started_at).strftime("%H:%M:%S")
        language = f" · {utterance.language}" if utterance.language else ""

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(4)

        self.meta_label = QLabel(f"{who} · {stamp}{language}")
        self.meta_label.setTextFormat(Qt.PlainText)
        self.meta_label.setObjectName("bubbleMeta")
        header.addWidget(self.meta_label, 1)

        self.edit_button = QPushButton("✎")
        self.edit_button.setObjectName("bubbleEditButton")
        self.edit_button.setToolTip(translate("Редактировать реплику"))
        self.edit_button.setAccessibleName(translate("Редактировать реплику"))
        self.edit_button.setFixedSize(30, 26)
        self.save_button = QPushButton("💾")
        self.save_button.setObjectName("bubbleSaveButton")
        self.save_button.setToolTip(translate("Сохранить · Ctrl+S"))
        self.save_button.setAccessibleName(translate("Сохранить реплику"))
        self.save_button.setFixedSize(30, 26)
        self.save_button.hide()
        self.cancel_edit_button = QPushButton("×")
        self.cancel_edit_button.setObjectName("bubbleCancelEditButton")
        self.cancel_edit_button.setToolTip(translate("Выйти из редактирования"))
        self.cancel_edit_button.setAccessibleName(
            translate("Выйти из редактирования")
        )
        self.cancel_edit_button.setFixedSize(30, 26)
        self.cancel_edit_button.hide()
        header.addWidget(self.edit_button)
        header.addWidget(self.save_button)
        header.addWidget(self.cancel_edit_button)

        self.text_label = QLabel(utterance.text or "...")
        self.text_label.setTextFormat(Qt.PlainText)
        self.text_label.setWordWrap(True)
        self.text_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.text_label.setObjectName("bubbleText")

        self.text_edit = QPlainTextEdit()
        self.text_edit.setObjectName("bubbleTextEdit")
        self.text_edit.setPlainText(utterance.text)
        self.text_edit.setMinimumHeight(76)
        self.text_edit.setMaximumHeight(220)
        self.text_edit.setProperty("editing", True)
        self.text_edit.hide()

        layout.addLayout(header)
        layout.addWidget(self.text_label)
        layout.addWidget(self.text_edit)
        self.setObjectName("selfBubble" if utterance.source == "self" else "remoteBubble")
        self.setMaximumWidth(560)

        if on_edit_requested is not None:
            self.edit_button.clicked.connect(
                lambda _checked=False: on_edit_requested(self.utterance.id)
            )
        if on_save_requested is not None:
            self.save_button.clicked.connect(on_save_requested)
        if on_cancel_requested is not None:
            self.cancel_edit_button.clicked.connect(on_cancel_requested)

    def begin_edit(self) -> None:
        self.text_edit.setPlainText(self.utterance.text)
        self.text_label.hide()
        self.text_edit.show()
        self.edit_button.hide()
        self.save_button.show()
        self.cancel_edit_button.show()
        self.text_edit.setFocus()
        self.text_edit.selectAll()

    def end_edit(self) -> None:
        self.text_edit.hide()
        self.text_label.show()
        self.save_button.hide()
        self.cancel_edit_button.hide()
        self.edit_button.show()

    def apply_utterance(self, utterance: Utterance) -> None:
        self.utterance = utterance
        self.text_edit.blockSignals(True)
        self.text_edit.setPlainText(utterance.text)
        self.text_edit.blockSignals(False)
        self.clear_search_highlight()

    def clear_search_highlight(self) -> None:
        self.text_label.setTextFormat(Qt.PlainText)
        self.text_label.setText(self.utterance.text or "...")
        self.text_label.setTextInteractionFlags(Qt.TextSelectableByMouse)

    def set_search_highlight(
        self,
        query: str,
        active_match_start: int | None = None,
    ) -> None:
        text = self.utterance.text or "..."
        ranges = _find_query_ranges(text, query)
        if not ranges:
            self.clear_search_highlight()
            return
        self.text_label.setTextFormat(Qt.RichText)
        self.text_label.setText(
            _highlighted_text_html(
                text,
                ranges,
                active_match_start=active_match_start,
            )
        )
        self.text_label.setTextInteractionFlags(Qt.TextSelectableByMouse)


def _find_query_ranges(text: str, query: str) -> list[tuple[int, int]]:
    if not query:
        return []
    lower_text = text.lower()
    lower_query = query.lower()
    ranges: list[tuple[int, int]] = []
    start = 0
    while True:
        index = lower_text.find(lower_query, start)
        if index < 0:
            break
        end = index + len(query)
        ranges.append((index, end))
        start = end
    return ranges


def _highlighted_text_html(
    text: str,
    ranges: list[tuple[int, int]],
    active_match_start: int | None,
) -> str:
    parts: list[str] = []
    cursor = 0
    for start, end in ranges:
        parts.append(_escape_bubble_html(text[cursor:start]))
        style = (
            "background-color:#fb923c;color:#111827;border-radius:3px;"
            if start == active_match_start
            else "background-color:#fde047;color:#111827;border-radius:3px;"
        )
        parts.append(
            f"<span style=\"{style}\">{_escape_bubble_html(text[start:end])}</span>"
        )
        cursor = end
    parts.append(_escape_bubble_html(text[cursor:]))
    return "".join(parts)


def _escape_bubble_html(value: str) -> str:
    return html.escape(value).replace("\n", "<br>")


class MainWindow(QMainWindow):
    def __init__(
        self,
        repository: TranscriptRepository,
        audio_backend: AudioBackend,
        database_file: Path | None = None,
    ) -> None:
        super().__init__()
        self.repository = repository
        self.audio_backend = audio_backend
        self.database_file = database_file or database_path()
        self.chat = ChatTranscript()
        self.signals = AppSignals()
        self.transcription_settings = load_transcription_settings()
        self.chat_export_settings = load_chat_export_settings()
        self.summary_export_settings = load_summary_export_settings()
        self.model_download_settings = load_model_download_settings()
        self.summary_settings = load_summary_settings()
        self.ui_settings = load_ui_settings()
        self.processing_settings = load_processing_settings()
        self._interface_language = resolve_interface_language(
            self.ui_settings.language_mode,
            QLocale.system().name(),
        )
        self._translator = InterfaceTranslator(self._interface_language)
        if (
            resolve_summary_backend(self.summary_settings.backend) == SUMMARY_BACKEND_OLLAMA
            and not ollama_service_available()
        ):
            self.summary_settings = replace(
                self.summary_settings,
                backend=SUMMARY_BACKEND_BUILTIN_GGUF,
            ).normalized()
            save_summary_settings(self.summary_settings)
        self.chat_exporter = ChatExporter()
        self.summary_exporter = SummaryExporter()
        self.summary_service = DialogSummaryService(self._new_summary_backend())
        self._summary_executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        self._cloud_executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=4,
            thread_name_prefix="pretty-listener-cloud",
        )
        self._cloud_config_error: str | None = None
        self._cloud_profile: dict[str, object] = {}
        self._cloud_profile_loaded_at = 0.0
        self._cloud_profile_loading = False
        self._cloud_operation_active = False
        self._auth_generation = 0
        self._auth_in_progress = False
        self._pending_cloud_switch = False
        self.auth_client: OidcAuthClient | None = None
        self.cloud_api: CloudApiClient | None = None
        self.cloud_processing: CloudProcessingService | None = None
        try:
            cloud_config = CloudConfig.from_environment()
            self.auth_client = OidcAuthClient(cloud_config)
            self.cloud_api = CloudApiClient(
                cloud_config,
                access_token=self.auth_client.access_token,
                refresh_access_token=self.auth_client.refresh_access_token,
            )
            self.cloud_processing = CloudProcessingService(self.cloud_api)
        except (CloudConfigError, ValueError) as exc:
            self._cloud_config_error = str(exc)
            logger.warning("cloud integration is disabled: %s", exc)
        self._whisper_runtime_model = self.transcription_settings.live_model_size
        self._whisper_runtime = self._resolve_runtime_for_settings(
            self.transcription_settings.live_model_size
        )
        self._whisper_runtime_by_model: dict[str, WhisperRuntime] = {
            self.transcription_settings.live_model_size: self._whisper_runtime,
        }
        self._whisper_model_path: str | None = None
        self._whisper_model_path_model: str | None = None
        self.transcription = self._new_transcription_service(
            self.transcription_settings.live_model_size,
            live_mode=True,
        )
        self.media_import = self._new_media_import_service(
            self.transcription_settings.model_size
        )
        self._listening = False
        self._live_stopping = False
        self._live_session = LiveSession()
        self._live_scheduler: BoundedLiveBatchScheduler | None = None
        self._live_echo_guard = LiveEchoGuard()
        self._live_envelopes_by_job: dict[str, LiveBatchEnvelope] = {}
        self._live_dialog_id: int | None = None
        self._live_echo_suppressed = 0
        self._live_queue_overflow = 0
        self._live_final_latency_seconds: list[float] = []
        self._live_drain_failure_message: str | None = None
        self._discarded_live_job_ids: set[str] = set()
        self._terminal_processing_job_ids: set[str] = set()
        self._terminal_processing_job_order: deque[str] = deque()
        self._live_capture_stop_thread: threading.Thread | None = None
        self._close_after_live_drain = False
        self._closing = False
        self._importing_media = False
        self._model_loading = False
        self.model_download_service = ModelDownloadService()
        self._model_install_executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="parakeet-install",
        )
        self._model_install_future: concurrent.futures.Future[
            ParakeetRuntime
        ] | None = None
        self._model_install_cancel_event: threading.Event | None = None
        self._active_model_download_job_id: str | None = None
        self._pending_stt_download: tuple[
            str,
            WhisperRuntime,
            tuple[str, str, str, int],
        ] | None = None
        self._summary_running = False
        self._summary_model_loading = False
        self._pending_summary_model_pull: str | None = None
        self._summary_started_at: float | None = None
        self._summary_source_count = 0
        self._summary_created_at: float | None = None
        self._summary_job_id: str | None = None
        self._summary_future: concurrent.futures.Future[str] | None = None
        self._summary_model_future: concurrent.futures.Future[str] | None = None
        self._summary_model_job_id: str | None = None
        self._summary_model_job_service: object | None = None
        self._stopped_summary_job_ids: set[str] = set()
        self._pending_after_model_load: Callable[[], None] | None = None
        self._pending_model_load_failure: Callable[[str], None] | None = None
        self._local_fallback_waiters: list[
            tuple[Callable[[], None], Callable[[str], None]]
        ] = []
        self._cloud_local_fallback_pending = False
        self._local_fallback_target: tuple[
            tuple[str, str, str, int], bool
        ] | None = None
        self._live_fallback_abort_pending = False
        self._model_load_key: tuple[str, str, str, int] | None = None
        self._model_load_generation = 0
        self._model_load_active_generation: int | None = None
        self._model_preload_future: concurrent.futures.Future[
            WhisperRuntime
        ] | None = None
        self._model_load_started_at: float | None = None
        self._model_load_model = ""
        self._model_load_is_live = False
        self._model_load_runtime_label = ""
        self._model_load_stage = ""
        self._model_load_downloaded_bytes: int | None = None
        self._model_load_total_bytes: int | None = None
        self._model_load_detail = ""
        self._preloaded_model_keys: set[tuple[str, str, str, int]] = set()
        self._import_paused = False
        self._import_stop_requested = False
        self._media_import_pause_reason: str | None = None
        self._media_import_stop_reason: str | None = None
        self._active_dialog_id: int | None = None
        self._loading_dialogs = False
        self._activity_by_device: dict[tuple[Source, str | None], ActivityUpdate] = {}
        self._media_import_queue: list[MediaImportQueueItem] = []
        self._media_import_total = 0
        self._media_import_done_count = 0
        self._media_import_single_dialog = False
        self._media_import_base_started_at = 0.0
        self._media_import_timeline_offset = 0.0
        self._media_import_warnings: list[str] = []
        self._media_import_current_item: MediaImportQueueItem | None = None
        self._media_current_duration_seconds = 0.0
        self._media_current_turn_total = 0
        self._media_current_turn_done = 0
        self._media_current_temp_audio_path: Path | None = None
        self._media_import_completed_weight = 0.0
        self._media_import_total_weight = 0.0
        self._media_import_item_by_job: dict[str, MediaImportQueueItem] = {}
        self._media_turn_queue: list[MediaTurnQueueItem] = []
        self._media_active_turns: dict[tuple[str, int], MediaTurnQueueItem] = {}
        self._media_turn_submission_generation: dict[tuple[str, int], int] = {}
        self._cloud_media_turn_keys: set[tuple[str, int]] = set()
        self._cloud_media_futures: dict[
            tuple[str, int], concurrent.futures.Future[object]
        ] = {}
        self._media_telemetry_by_job: dict[str, MediaImportTelemetry] = {}
        self._media_import_max_inflight_turns = self._transcription_worker_count(
            self.transcription_settings.model_size,
            self._resolve_runtime_for_settings(self.transcription_settings.model_size),
            self.transcription_settings.worker_limit,
        )
        self._media_import_adaptive_limit = 1
        self._media_import_last_stable_worker_limit = 1
        self._media_import_max_reached_workers = 1
        self._media_import_oom_events = 0
        self._media_import_memory_warning_shown = False
        self._media_import_warmed_turn_slots = 0
        self._processing_jobs: dict[str, ProcessingProgress] = {}
        self._job_dialog_ids: dict[str, int] = {}
        self._job_speaker_assignments: dict[str, dict[int, int | None]] = {}
        self._job_provisional_speaker_clusters: dict[str, set[int]] = {}
        self._pending_turn_results: dict[str, list[TranscribedTurnResult]] = {}
        self._ordered_turn_results: dict[
            str, dict[int, TranscribedTurnResult]
        ] = {}
        self._ordered_turn_terminal: dict[str, set[int]] = {}
        self._next_turn_index_by_job: dict[str, int] = {}
        self._job_turn_totals: dict[str, int] = {}
        self._streamed_job_ids: set[str] = set()
        self._inserted_turn_keys: set[tuple[str, int]] = set()
        self._job_sources: dict[str, Source] = {}
        self._live_active_turns: set[tuple[str, int]] = set()
        self._live_turn_total_by_job: dict[str, int] = {}
        self._live_turn_done_by_job: dict[str, int] = {}
        self._live_batches_by_job: dict[str, AudioBatch] = {}
        self._chat_bubbles_by_utterance_id: dict[int, Bubble] = {}
        self._chat_rows_by_utterance_id: dict[int, QWidget] = {}
        self._chat_search_query = ""
        self._chat_search_matches: list[ChatSearchMatch] = []
        self._chat_search_index = -1
        self._edit_session: EditSession | None = None
        self._navigation_guard_active = False
        self._summary_previous_index = -1
        self._previous_tab_index = 0
        self._applying_theme = False
        self._applied_theme_mode: str | None = None
        self._restoring_sidebar_width = False
        self._desired_sidebar_width = self.ui_settings.dialog_sidebar_width

        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon(str(app_icon_path())))
        self.resize(900, 720)
        self._build_ui()
        self._connect_signals()
        self._load_history()
        QTimer.singleShot(0, self._restore_cloud_session)

    def _build_ui(self) -> None:
        root = QWidget()
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(16, 12, 16, 16)
        root_layout.setSpacing(0)

        self.dialog_panel = QWidget()
        self.dialog_panel.setObjectName("dialogPanel")
        self.dialog_panel.setMinimumWidth(MIN_DIALOG_SIDEBAR_WIDTH)
        dialog_layout = QVBoxLayout(self.dialog_panel)
        dialog_layout.setContentsMargins(12, 12, 12, 12)
        dialog_layout.setSpacing(10)
        dialog_title = QLabel("Диалоги")
        dialog_title.setObjectName("sectionTitle")
        dialog_layout.addWidget(dialog_title)

        self.new_dialog_button = QPushButton("Новый")
        self.recognize_button = QPushButton("Распознать")
        self.rename_dialog_button = QPushButton("Переименовать")
        self.delete_dialog_button = QPushButton("Удалить")
        first_dialog_buttons = QHBoxLayout()
        first_dialog_buttons.setSpacing(8)
        first_dialog_buttons.addWidget(self.new_dialog_button, 1)
        first_dialog_buttons.addWidget(self.recognize_button, 1)
        second_dialog_buttons = QHBoxLayout()
        second_dialog_buttons.setSpacing(8)
        second_dialog_buttons.addWidget(self.rename_dialog_button, 1)
        second_dialog_buttons.addWidget(self.delete_dialog_button, 1)
        dialog_layout.addLayout(first_dialog_buttons)

        self.media_import_progress = QProgressBar()
        self.media_import_progress.setObjectName("mediaImportProgress")
        self.media_import_progress.setRange(0, 100)
        self.media_import_progress.setValue(0)
        self.media_import_progress.setFormat("Распознавание: idle")
        self.media_import_progress.hide()
        dialog_layout.addWidget(self.media_import_progress)

        self.dialog_list = QListWidget()
        self.dialog_list.setObjectName("dialogList")
        self.dialog_list.setSelectionMode(QAbstractItemView.SingleSelection)
        dialog_layout.addWidget(self.dialog_list, 1)
        dialog_layout.addLayout(second_dialog_buttons)

        self.main_panel = QWidget()
        self.main_panel.setObjectName("mainPanel")
        main_layout = QVBoxLayout(self.main_panel)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(10)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.start_button = QPushButton("● Старт")
        self.start_button.setObjectName("startButton")
        self.start_button.setToolTip("Start / продолжить")
        self.pause_button = QPushButton("Ⅱ Пауза")
        self.pause_button.setObjectName("pauseButton")
        self.pause_button.setToolTip("Пауза импорта")
        self.stop_button = QPushButton("■ Стоп")
        self.stop_button.setObjectName("stopButton")
        self.stop_button.setToolTip("Stop")
        self.pause_button.setEnabled(False)
        self.stop_button.setEnabled(False)
        self.model_combo = QComboBox()
        self.model_combo.addItems(list(MODEL_CHOICES))
        self.model_combo.setCurrentText(self.transcription_settings.model_size)
        self.model_combo.hide()
        self.settings_summary_label = QLabel("")
        self.settings_summary_label.setObjectName("settingsSummary")
        self.settings_summary_label.setMinimumWidth(0)
        self.settings_summary_label.setSizePolicy(
            QSizePolicy.Ignored,
            QSizePolicy.Preferred,
        )
        self.runtime_label = QLabel(self._whisper_runtime.label)
        self.runtime_label.setObjectName("runtimeLabel")
        self.runtime_label.setToolTip(self._whisper_runtime.reason)
        self.runtime_label.setMinimumWidth(0)
        self.runtime_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.settings_button = QPushButton("⚙")
        self.settings_button.setObjectName("settingsButton")
        self.settings_button.setToolTip("Настройки")
        self.settings_button.setMinimumSize(46, 38)
        self.account_button = QPushButton("Войти")
        self.account_button.setObjectName("accountButton")
        self.account_button.setToolTip("Войти в аккаунт")
        self.account_button.setMinimumHeight(38)
        self.status_label = QLabel("Ожидание")
        self.status_label.setObjectName("statusLabel")
        self.status_label.setMinimumWidth(0)
        self.status_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

        toolbar.addWidget(self.start_button)
        toolbar.addWidget(self.pause_button)
        toolbar.addWidget(self.stop_button)
        toolbar.addWidget(self.settings_summary_label)
        toolbar.addWidget(self.runtime_label)
        toolbar.addStretch(1)
        toolbar.addWidget(self.status_label)
        toolbar.addWidget(self.account_button)
        toolbar.addWidget(self.settings_button)
        main_layout.addLayout(toolbar)

        meters = QHBoxLayout()
        meters.setSpacing(10)
        self.input_meter = self._make_meter("Вход", "inputMeter")
        self.output_meter = self._make_meter("Выход", "outputMeter")
        meter_divider = QWidget()
        meter_divider.setObjectName("meterDivider")
        meter_divider.setFixedWidth(1)
        meters.addWidget(self.input_meter, 1)
        meters.addWidget(meter_divider)
        meters.addWidget(self.output_meter, 1)
        main_layout.addLayout(meters)
        self.processing_progress = QProgressBar()
        self.processing_progress.setObjectName("processingProgress")
        self.processing_progress.setRange(0, 100)
        self.processing_progress.setValue(0)
        self.processing_progress.setFormat("Обработка: idle")
        self.processing_progress.setTextVisible(True)
        main_layout.addWidget(self.processing_progress)
        self.processing_detail_label = QLabel("")
        self.processing_detail_label.setObjectName("processingDetail")
        self.processing_detail_label.setWordWrap(True)
        self.processing_detail_label.hide()
        main_layout.addWidget(self.processing_detail_label)

        navigation_layout = QHBoxLayout()
        navigation_layout.setSpacing(6)
        self.chat_tab_button = QPushButton("Чат")
        self.chat_tab_button.setObjectName("tabSwitchButton")
        self.speakers_tab_button = QPushButton("Собеседники")
        self.speakers_tab_button.setObjectName("tabSwitchButton")
        self.download_tab_button = QPushButton("Скачивание")
        self.download_tab_button.setObjectName("tabSwitchButton")
        self.summary_tab_button = QPushButton("Саммери")
        self.summary_tab_button.setObjectName("tabSwitchButton")
        for button in (
            self.chat_tab_button,
            self.speakers_tab_button,
            self.download_tab_button,
            self.summary_tab_button,
        ):
            button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        navigation_layout.addWidget(self.chat_tab_button)
        navigation_layout.addWidget(self.speakers_tab_button)
        navigation_layout.addWidget(self.download_tab_button)
        navigation_layout.addWidget(self.summary_tab_button)

        chat_tab = QWidget()
        chat_tab_layout = QVBoxLayout(chat_tab)
        chat_tab_layout.setContentsMargins(0, 0, 0, 0)
        chat_tab_layout.setSpacing(10)

        self.chat_search_widget = QWidget()
        self.chat_search_widget.setObjectName("chatSearchWidget")
        self.chat_search_widget.setMinimumWidth(0)
        self.chat_search_widget.setSizePolicy(
            QSizePolicy.Expanding,
            QSizePolicy.Fixed,
        )
        chat_search_layout = QHBoxLayout(self.chat_search_widget)
        chat_search_layout.setContentsMargins(0, 0, 0, 0)
        chat_search_layout.setSpacing(6)
        self.chat_search_input = QLineEdit()
        self.chat_search_input.setObjectName("chatSearchInput")
        self.chat_search_input.setPlaceholderText("Поиск в чате")
        self.chat_search_input.setMinimumWidth(0)
        self.chat_search_input.setMaximumWidth(9999)
        self.chat_search_input.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.chat_search_count_label = QLabel("0/0")
        self.chat_search_count_label.setObjectName("chatSearchCount")
        self.chat_search_count_label.setFixedWidth(38)
        self.chat_search_count_label.setAlignment(Qt.AlignCenter)
        self.chat_search_previous_button = QPushButton("↑")
        self.chat_search_previous_button.setObjectName("searchNavButton")
        self.chat_search_previous_button.setToolTip("Предыдущее совпадение")
        self.chat_search_next_button = QPushButton("↓")
        self.chat_search_next_button.setObjectName("searchNavButton")
        self.chat_search_next_button.setToolTip("Следующее совпадение")
        for button in (
            self.chat_search_previous_button,
            self.chat_search_next_button,
        ):
            button.setFixedSize(30, 30)
            button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        chat_search_layout.addWidget(self.chat_search_input)
        chat_search_layout.addWidget(self.chat_search_count_label)
        chat_search_layout.addWidget(self.chat_search_previous_button)
        chat_search_layout.addWidget(self.chat_search_next_button)
        navigation_layout.addWidget(self.chat_search_widget, 1)
        main_layout.addLayout(navigation_layout)

        self.tabs = QTabWidget()
        self.tabs.tabBar().hide()

        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setObjectName("chatScroll")
        self.chat_widget = QWidget()
        self.chat_widget.setObjectName("chatWidget")
        self.chat_layout = QVBoxLayout(self.chat_widget)
        self.chat_layout.setContentsMargins(8, 8, 8, 8)
        self.chat_layout.setSpacing(8)
        self.chat_layout.addStretch(1)
        self.scroll_area.setWidget(self.chat_widget)
        chat_tab_layout.addWidget(self.scroll_area, 1)

        speakers_tab = QWidget()
        speakers_layout = QVBoxLayout(speakers_tab)
        speakers_layout.setContentsMargins(8, 8, 8, 8)
        speakers_layout.setSpacing(8)
        self.speakers_table = QTableWidget(0, 5)
        self.speakers_table.setHorizontalHeaderLabels(
            ["ID", "Имя", "Основной", "Фразы", "Voiceprints"]
        )
        self.speakers_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.speakers_table.setSelectionMode(QAbstractItemView.MultiSelection)
        self.speakers_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        speakers_layout.addWidget(self.speakers_table, 1)

        speaker_buttons = QHBoxLayout()
        self.rename_speaker_button = QPushButton("Переименовать")
        self.merge_speakers_button = QPushButton("Объединить")
        self.delete_speaker_button = QPushButton("Удалить метки")
        self.refresh_speakers_button = QPushButton("Обновить")
        speaker_buttons.addWidget(self.rename_speaker_button)
        speaker_buttons.addWidget(self.merge_speakers_button)
        speaker_buttons.addWidget(self.delete_speaker_button)
        speaker_buttons.addWidget(self.refresh_speakers_button)
        speaker_buttons.addStretch(1)
        speakers_layout.addLayout(speaker_buttons)

        download_tab = QScrollArea()
        download_tab.setObjectName("downloadScroll")
        download_tab.setWidgetResizable(True)
        download_tab.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        download_content = QWidget()
        download_content.setObjectName("downloadContent")
        download_tab.setWidget(download_content)
        download_layout = QVBoxLayout(download_content)
        download_layout.setContentsMargins(8, 8, 8, 8)
        download_layout.setSpacing(14)

        download_title = QLabel("Скачивание чата")
        download_title.setObjectName("sectionTitle")
        download_layout.addWidget(download_title)

        self.export_dialog_label = QLabel("Выберите диалог для экспорта")
        self.export_dialog_label.setObjectName("settingsHint")
        self.export_dialog_label.setWordWrap(True)
        download_layout.addWidget(self.export_dialog_label)

        format_title = QLabel("Форматы")
        format_title.setObjectName("settingsSummary")
        download_layout.addWidget(format_title)

        format_rows = QVBoxLayout()
        format_rows.setSpacing(8)
        self.export_format_checkboxes: dict[str, object] = {}
        for row_start in range(0, len(self._export_format_choices()), 3):
            row_layout = QHBoxLayout()
            row_layout.setSpacing(10)
            for value, label in self._export_format_choices()[row_start:row_start + 3]:
                checkbox = QCheckBox(label)
                checkbox.setObjectName("exportFormatCheck")
                self.export_format_checkboxes[value] = checkbox
                row_layout.addWidget(checkbox, 1)
            row_layout.addStretch(1)
            format_rows.addLayout(row_layout)
        download_layout.addLayout(format_rows)

        export_form = QFormLayout()
        export_form.setLabelAlignment(Qt.AlignLeft)
        export_form.setFormAlignment(Qt.AlignTop)
        export_form.setHorizontalSpacing(18)
        export_form.setVerticalSpacing(12)

        self.export_time_combo = QComboBox()
        for value, label in self._export_time_choices():
            self.export_time_combo.addItem(label, value)

        self.export_speaker_combo = QComboBox()
        for value, label in self._export_speaker_choices():
            self.export_speaker_combo.addItem(label, value)

        export_form.addRow("Время", self.export_time_combo)
        export_form.addRow("Собеседник", self.export_speaker_combo)
        download_layout.addLayout(export_form)

        export_hint = QLabel("Строка экспорта: дата время / собеседник / текст")
        export_hint.setObjectName("settingsHint")
        export_hint.setWordWrap(True)
        download_layout.addWidget(export_hint)

        export_actions = QHBoxLayout()
        export_actions.addStretch(1)
        self.export_save_button = QPushButton("Скачать")
        self.export_save_button.setObjectName("exportButton")
        self.export_save_button.setToolTip("Сохранить выбранный диалог")
        export_actions.addWidget(self.export_save_button)
        download_layout.addLayout(export_actions)

        summary_download_title = QLabel("Скачивание саммери")
        summary_download_title.setObjectName("sectionTitle")
        download_layout.addWidget(summary_download_title)

        self.summary_export_dialog_label = QLabel(
            "Выберите сохранённую версию саммери"
        )
        self.summary_export_dialog_label.setObjectName("settingsHint")
        self.summary_export_dialog_label.setWordWrap(True)
        download_layout.addWidget(self.summary_export_dialog_label)

        summary_format_title = QLabel("Форматы саммери")
        summary_format_title.setObjectName("settingsSummary")
        download_layout.addWidget(summary_format_title)
        summary_format_rows = QVBoxLayout()
        summary_format_rows.setSpacing(8)
        self.summary_export_format_checkboxes: dict[str, object] = {}
        for row_start in range(0, len(self._export_format_choices()), 3):
            row_layout = QHBoxLayout()
            row_layout.setSpacing(10)
            for value, label in self._export_format_choices()[row_start:row_start + 3]:
                checkbox = QCheckBox(label)
                checkbox.setObjectName("summaryExportFormatCheck")
                self.summary_export_format_checkboxes[value] = checkbox
                row_layout.addWidget(checkbox, 1)
            row_layout.addStretch(1)
            summary_format_rows.addLayout(row_layout)
        download_layout.addLayout(summary_format_rows)

        summary_export_actions = QHBoxLayout()
        summary_export_actions.addStretch(1)
        self.summary_export_save_button = QPushButton("Скачать саммери")
        self.summary_export_save_button.setObjectName("summaryExportButton")
        self.summary_export_save_button.setToolTip(
            "Сохранить выбранную версию саммери"
        )
        summary_export_actions.addWidget(self.summary_export_save_button)
        download_layout.addLayout(summary_export_actions)
        download_layout.addStretch(1)

        summary_tab = QWidget()
        summary_layout = QVBoxLayout(summary_tab)
        summary_layout.setContentsMargins(8, 8, 8, 8)
        summary_layout.setSpacing(10)
        summary_actions = QHBoxLayout()
        summary_actions.setSpacing(8)
        self.prepare_summary_button = QPushButton("Подготовить саммери")
        self.prepare_summary_button.setObjectName("summaryButton")
        self.prepare_summary_button.setToolTip(
            "Собрать структурное саммери текущего диалога"
        )
        self.summary_version_combo = QComboBox()
        self.summary_version_combo.setObjectName("summaryVersionCombo")
        self.summary_version_combo.setMinimumWidth(0)
        self.summary_version_combo.setSizePolicy(
            QSizePolicy.Expanding,
            QSizePolicy.Fixed,
        )
        summary_actions.addWidget(self.prepare_summary_button)
        summary_actions.addWidget(self.summary_version_combo, 1)
        self.summary_edit_button = QPushButton("✎")
        self.summary_edit_button.setObjectName("summaryEditButton")
        self.summary_edit_button.setToolTip("Редактировать саммери")
        self.summary_edit_button.setAccessibleName("Редактировать саммери")
        self.summary_edit_button.setFixedSize(38, 36)
        self.summary_save_button = QPushButton("💾")
        self.summary_save_button.setObjectName("summarySaveButton")
        self.summary_save_button.setToolTip("Сохранить · Ctrl+S")
        self.summary_save_button.setAccessibleName("Сохранить саммери")
        self.summary_save_button.setFixedSize(38, 36)
        self.summary_save_button.hide()
        self.summary_cancel_edit_button = QPushButton("×")
        self.summary_cancel_edit_button.setObjectName("summaryCancelEditButton")
        self.summary_cancel_edit_button.setToolTip("Выйти из редактирования")
        self.summary_cancel_edit_button.setAccessibleName(
            "Выйти из редактирования"
        )
        self.summary_cancel_edit_button.setFixedSize(38, 36)
        self.summary_cancel_edit_button.hide()
        summary_actions.addWidget(self.summary_edit_button)
        summary_actions.addWidget(self.summary_save_button)
        summary_actions.addWidget(self.summary_cancel_edit_button)
        summary_layout.addLayout(summary_actions)

        self.summary_progress = QProgressBar()
        self.summary_progress.setObjectName("summaryProgress")
        self.summary_progress.setRange(0, 100)
        self.summary_progress.setValue(0)
        self.summary_progress.setFormat("Саммери: idle")
        summary_layout.addWidget(self.summary_progress)

        self.summary_text = QPlainTextEdit()
        self.summary_text.setObjectName("summaryText")
        self.summary_text.setReadOnly(True)
        self.summary_text.setPlaceholderText("Здесь появится саммери выбранного диалога")
        summary_layout.addWidget(self.summary_text, 1)

        self.save_edit_shortcut = QShortcut(QKeySequence.Save, self)

        self.tabs.addTab(chat_tab, "Чат")
        self.tabs.addTab(speakers_tab, "Собеседники")
        self.tabs.addTab(download_tab, "Скачивание")
        self.tabs.addTab(summary_tab, "Саммери")
        main_layout.addWidget(self.tabs, 1)

        self.main_splitter = QSplitter(Qt.Horizontal)
        self.main_splitter.setObjectName("mainSplitter")
        self.main_splitter.setChildrenCollapsible(False)
        self.main_splitter.setHandleWidth(10)
        self.main_splitter.addWidget(self.dialog_panel)
        self.main_splitter.addWidget(self.main_panel)
        self.main_splitter.setStretchFactor(0, 0)
        self.main_splitter.setStretchFactor(1, 1)
        root_layout.addWidget(self.main_splitter, 1)

        self._sidebar_width_save_timer = QTimer(self)
        self._sidebar_width_save_timer.setSingleShot(True)
        self._sidebar_width_save_timer.setInterval(250)

        self.setCentralWidget(root)
        self._load_export_settings_to_controls()
        self._load_summary_export_settings_to_controls()
        self._refresh_tab_switch_buttons()
        self._refresh_settings_summary()
        self._localize_widget_tree(self)
        self._apply_theme()
        self._configure_splitter_sizes()

    def _t(self, value: str) -> str:
        return self._translator.text(value)

    def _localize_widget_tree(self, root: QWidget) -> None:
        widgets = [root, *root.findChildren(QWidget)]
        for widget in widgets:
            accessible_name = widget.accessibleName()
            translated_accessible_name = self._t(accessible_name)
            if translated_accessible_name != accessible_name:
                widget.setAccessibleName(translated_accessible_name)
            tooltip = widget.toolTip()
            translated_tooltip = self._t(tooltip)
            if translated_tooltip != tooltip:
                widget.setToolTip(translated_tooltip)
            if isinstance(widget, QLabel):
                text = widget.text()
                translated = self._t(text)
                if translated != text:
                    widget.setText(translated)
            elif isinstance(widget, (QPushButton, QCheckBox)):
                text = widget.text()
                translated = self._t(text)
                if translated != text:
                    widget.setText(translated)
            if isinstance(widget, QLineEdit):
                placeholder = widget.placeholderText()
                translated = self._t(placeholder)
                if translated != placeholder:
                    widget.setPlaceholderText(translated)
            elif isinstance(widget, QPlainTextEdit):
                placeholder = widget.placeholderText()
                translated = self._t(placeholder)
                if translated != placeholder:
                    widget.setPlaceholderText(translated)
            elif isinstance(widget, QSpinBox):
                suffix = widget.suffix()
                translated = self._t(suffix)
                if translated != suffix:
                    widget.setSuffix(translated)
            elif isinstance(widget, QProgressBar):
                value = widget.format()
                translated = self._t(value)
                if translated != value:
                    widget.setFormat(translated)
            elif isinstance(widget, QComboBox):
                signals_were_blocked = widget.blockSignals(True)
                try:
                    for index in range(widget.count()):
                        text = widget.itemText(index)
                        translated = self._t(text)
                        if translated != text:
                            widget.setItemText(index, translated)
                finally:
                    widget.blockSignals(signals_were_blocked)
            elif isinstance(widget, QTabWidget):
                for index in range(widget.count()):
                    text = widget.tabText(index)
                    translated = self._t(text)
                    if translated != text:
                        widget.setTabText(index, translated)
            elif isinstance(widget, QTableWidget):
                for column in range(widget.columnCount()):
                    item = widget.horizontalHeaderItem(column)
                    if item is not None:
                        text = item.text()
                        translated = self._t(text)
                        if translated != text:
                            item.setText(translated)
        title = root.windowTitle()
        translated_title = self._t(title)
        if translated_title != title:
            root.setWindowTitle(translated_title)

    def _configure_splitter_sizes(self) -> None:
        search_fixed_width = (
            self.chat_search_count_label.width()
            + self.chat_search_previous_button.width()
            + self.chat_search_next_button.width()
            + (3 * 6)
        )
        self.chat_search_widget.setMinimumWidth(search_fixed_width)

        tab_buttons = (
            self.chat_tab_button,
            self.speakers_tab_button,
            self.download_tab_button,
            self.summary_tab_button,
        )
        fixed_navigation_width = sum(
            max(button.minimumWidth(), button.sizeHint().width())
            for button in tab_buttons
        )
        fixed_navigation_width += search_fixed_width + (4 * 6)
        self.main_panel.setMinimumWidth(fixed_navigation_width)

        self._restore_sidebar_width()
        QTimer.singleShot(0, self._restore_sidebar_width)

    def _restore_sidebar_width(self) -> None:
        available_width = self.main_splitter.width() - self.main_splitter.handleWidth()
        if available_width <= 0:
            return
        maximum_sidebar_width = max(
            MIN_DIALOG_SIDEBAR_WIDTH,
            available_width - self.main_panel.minimumWidth(),
        )
        sidebar_width = min(
            self._desired_sidebar_width,
            maximum_sidebar_width,
        )
        right_width = max(1, available_width - sidebar_width)
        self._restoring_sidebar_width = True
        try:
            self.main_splitter.setSizes([sidebar_width, right_width])
        finally:
            self._restoring_sidebar_width = False

    def _schedule_sidebar_width_save(self, *_args: object) -> None:
        if self._restoring_sidebar_width:
            return
        sizes = self.main_splitter.sizes()
        if sizes:
            self._desired_sidebar_width = max(
                MIN_DIALOG_SIDEBAR_WIDTH,
                sizes[0],
            )
        self._sidebar_width_save_timer.start()

    def _persist_sidebar_width(self) -> None:
        sidebar_width = self._desired_sidebar_width
        if sidebar_width == self.ui_settings.dialog_sidebar_width:
            return
        self.ui_settings = replace(
            self.ui_settings,
            dialog_sidebar_width=sidebar_width,
        ).normalized()
        try:
            save_ui_settings(self.ui_settings)
        except OSError:
            logger.exception("failed to persist dialog sidebar width")

    def _apply_theme(self) -> None:
        palette = QApplication.palette()
        window_color = palette.window().color()
        theme_mode = self.ui_settings.theme_mode
        if theme_mode == THEME_SYSTEM:
            theme_mode = THEME_BLUE if window_color.value() < 128 else THEME_WHITE
        if self._applying_theme:
            return
        if self._applied_theme_mode == theme_mode and self.styleSheet():
            return
        colors = self._theme_colors(theme_mode)
        self._applying_theme = True
        self._applied_theme_mode = theme_mode
        try:
            self.setStyleSheet(
                f"""
            QMainWindow {{
                background: {colors["app_bg"]};
                color: {colors["text"]};
            }}
            QDialog {{
                background: {colors["panel"]};
                color: {colors["text"]};
            }}
            QWidget {{
                color: {colors["text"]};
                font-size: 13px;
            }}
            #dialogPanel {{
                background: {colors["panel"]};
                border: 1px solid {colors["border"]};
                border-radius: 8px;
            }}
            #mainPanel {{
                background: transparent;
            }}
            QSplitter#mainSplitter::handle:horizontal {{
                background: transparent;
                margin: 4px 3px;
                border-radius: 2px;
            }}
            QSplitter#mainSplitter::handle:horizontal:hover {{
                background: {colors["border"]};
            }}
            QScrollArea#settingsScrollArea {{
                border: none;
                background: {colors["panel"]};
            }}
            QScrollArea#downloadScroll {{
                border: none;
                background: {colors["panel"]};
            }}
            #settingsContent {{
                background: {colors["panel"]};
            }}
            #downloadContent {{
                background: {colors["panel"]};
            }}
            #sectionTitle {{
                color: {colors["text"]};
                font-size: 16px;
                font-weight: 600;
            }}
            QPushButton {{
                padding: 8px 12px;
                border: 1px solid {colors["border"]};
                border-radius: 8px;
                background: {colors["control"]};
                color: {colors["text"]};
            }}
            QPushButton:hover {{
                background: {colors["control_hover"]};
            }}
            QPushButton:disabled {{
                color: {colors["muted"]};
                background: {colors["disabled"]};
            }}
            QPushButton#startButton {{
                color: {colors["record"]};
                font-size: 15px;
                font-weight: 400;
                min-width: 86px;
            }}
            QPushButton#pauseButton {{
                color: {colors["pause"]};
                font-size: 15px;
                font-weight: 400;
                min-width: 86px;
            }}
            QPushButton#stopButton {{
                color: {colors["record"]};
                font-size: 15px;
                font-weight: 400;
                min-width: 86px;
            }}
            QPushButton#settingsButton {{
                min-width: 46px;
                min-height: 38px;
                padding: 6px 10px;
                font-size: 22px;
                font-weight: 700;
            }}
            QPushButton#accountButton {{
                min-height: 38px;
                padding: 6px 12px;
                font-size: 14px;
                font-weight: 600;
            }}
            QPushButton#searchNavButton {{
                min-width: 30px;
                min-height: 30px;
                padding: 0;
                font-size: 14px;
                font-weight: 700;
            }}
            QPushButton#tabSwitchButton {{
                padding: 9px 14px;
                border: 1px solid {colors["border"]};
                border-radius: 8px;
                background: {colors["control"]};
                color: {colors["muted_text"]};
            }}
            QPushButton#tabSwitchButton[active="true"] {{
                background: {colors["panel"]};
                color: {colors["text"]};
            }}
            QComboBox {{
                padding: 7px 10px;
                border: 1px solid {colors["border"]};
                border-radius: 8px;
                background: {colors["control"]};
                color: {colors["text"]};
            }}
            QCheckBox {{
                spacing: 8px;
                color: {colors["text"]};
                padding: 6px 4px;
            }}
            QCheckBox::indicator {{
                width: 16px;
                height: 16px;
                border: 1px solid {colors["border"]};
                border-radius: 4px;
                background: {colors["control"]};
            }}
            QCheckBox::indicator:checked {{
                background: {colors["accent"]};
                border-color: {colors["accent"]};
            }}
            QCheckBox::indicator:disabled {{
                background: {colors["disabled"]};
            }}
            QSpinBox {{
                padding: 7px 10px;
                border: 1px solid {colors["border"]};
                border-radius: 8px;
                background: {colors["control"]};
                color: {colors["text"]};
            }}
            QLineEdit {{
                padding: 8px 10px;
                border: 1px solid {colors["border"]};
                border-radius: 8px;
                background: {colors["control"]};
                color: {colors["text"]};
                min-height: 24px;
            }}
            QLineEdit#chatSearchInput {{
                min-height: 20px;
                padding: 5px 9px;
            }}
            QLineEdit#chatSearchInput[searchState="miss"] {{
                border-color: {colors["pause"]};
            }}
            QPlainTextEdit {{
                border: 1px solid {colors["border"]};
                border-radius: 8px;
                background: {colors["panel"]};
                color: {colors["text"]};
                padding: 10px;
                selection-background-color: {colors["selection"]};
                selection-color: {colors["text"]};
            }}
            QPlainTextEdit#summaryText[editing="true"],
            QPlainTextEdit#bubbleTextEdit[editing="true"] {{
                border: 2px solid {colors["record"]};
            }}
            QComboBox QAbstractItemView {{
                background: {colors["panel"]};
                color: {colors["text"]};
                selection-background-color: {colors["selection"]};
            }}
            QTabWidget::pane {{
                border: 0;
            }}
            QTabBar::tab {{
                padding: 9px 14px;
                margin-right: 4px;
                border: 1px solid {colors["border"]};
                border-radius: 8px;
                background: {colors["control"]};
                color: {colors["muted_text"]};
            }}
            QTabBar::tab:selected {{
                background: {colors["panel"]};
                color: {colors["text"]};
            }}
            QTableWidget {{
                border: 1px solid {colors["border"]};
                border-radius: 8px;
                background: {colors["panel"]};
                color: {colors["text"]};
                gridline-color: {colors["subtle"]};
                selection-background-color: {colors["selection"]};
                selection-color: {colors["text"]};
            }}
            QHeaderView::section {{
                background: {colors["control"]};
                color: {colors["muted_text"]};
                border: 0;
                padding: 7px;
            }}
            #statusLabel {{
                color: {colors["muted_text"]};
            }}
            #settingsSummary {{
                color: {colors["text"]};
                padding: 0 4px;
                font-weight: 600;
            }}
            #runtimeLabel {{
                color: {colors["muted_text"]};
                padding-left: 4px;
            }}
            #chatSearchWidget {{
                background: transparent;
            }}
            #chatSearchCount {{
                color: {colors["muted_text"]};
                font-size: 12px;
            }}
            #processingDetail {{
                color: {colors["muted_text"]};
                padding: 0 4px;
            }}
            #settingsWarning, #summaryWarningValue {{
                color: {colors["record"]};
                font-weight: 600;
            }}
            #settingsHint, #summaryMemoryValue, #summaryContextValue {{
                color: {colors["muted_text"]};
            }}
            #dialogList {{
                border: 1px solid {colors["border"]};
                border-radius: 8px;
                background: {colors["panel"]};
                color: {colors["text"]};
                outline: 0;
            }}
            #dialogList::item {{
                padding: 9px 8px;
                border-bottom: 1px solid {colors["subtle"]};
            }}
            #dialogList::item:selected {{
                background: {colors["selection"]};
                color: {colors["text"]};
            }}
            QProgressBar {{
                height: 14px;
                border: 1px solid {colors["border"]};
                border-radius: 7px;
                background: {colors["progress_bg"]};
                color: {colors["muted_text"]};
                font-size: 10px;
                text-align: center;
            }}
            QProgressBar#inputMeter::chunk {{
                border-radius: 6px;
                background: {colors["input"]};
            }}
            QProgressBar#outputMeter::chunk {{
                border-radius: 6px;
                background: {colors["record"]};
            }}
            QProgressBar#mediaImportProgress::chunk {{
                border-radius: 6px;
                background: {colors["accent"]};
            }}
            QProgressBar#processingProgress::chunk {{
                border-radius: 6px;
                background: {colors["muted"]};
            }}
            QProgressBar#summaryProgress::chunk {{
                border-radius: 6px;
                background: {colors["accent"]};
            }}
            #meterDivider {{
                background: {colors["border"]};
            }}
            #chatScroll {{
                border: 1px solid {colors["border"]};
                border-radius: 8px;
                background: {colors["panel"]};
            }}
            #chatWidget {{
                background: {colors["panel"]};
            }}
            #remoteBubble, #selfBubble {{
                border-radius: 8px;
            }}
            #remoteBubble {{
                background: {colors["remote_bubble"]};
                border: 1px solid {colors["remote_border"]};
            }}
            #selfBubble {{
                background: {colors["self_bubble"]};
                border: 1px solid {colors["self_border"]};
            }}
            #bubbleMeta {{
                color: {colors["muted_text"]};
                font-size: 11px;
            }}
            #bubbleText {{
                color: {colors["text"]};
                font-size: 14px;
            }}
            QPushButton#bubbleEditButton,
            QPushButton#bubbleSaveButton,
            QPushButton#bubbleCancelEditButton,
            QPushButton#summaryEditButton,
            QPushButton#summarySaveButton,
            QPushButton#summaryCancelEditButton {{
                padding: 0;
                font-size: 16px;
            }}
            """
            )
        finally:
            self._applying_theme = False

    @staticmethod
    def _theme_colors(theme_mode: str) -> dict[str, str]:
        if theme_mode == THEME_BLUE:
            return {
                "app_bg": "#111827",
                "panel": "#18202d",
                "control": "#1f2937",
                "control_hover": "#263244",
                "disabled": "#18202d",
                "border": "#334155",
                "subtle": "#263244",
                "text": "#e5e7eb",
                "muted_text": "#a9b4c2",
                "muted": "#64748b",
                "selection": "#1e3a5f",
                "progress_bg": "#111827",
                "input": "#3b82f6",
                "record": "#ef4444",
                "pause": "#eab308",
                "accent": "#8b9cff",
                "remote_bubble": "#202b3a",
                "remote_border": "#334155",
                "self_bubble": "#163827",
                "self_border": "#256d46",
            }
        if theme_mode == THEME_BLACK:
            return {
                "app_bg": "#090909",
                "panel": "#121212",
                "control": "#1b1b1b",
                "control_hover": "#252525",
                "disabled": "#151515",
                "border": "#363636",
                "subtle": "#242424",
                "text": "#f1f1f1",
                "muted_text": "#aaaaaa",
                "muted": "#747474",
                "selection": "#294765",
                "progress_bg": "#0c0c0c",
                "input": "#3b82f6",
                "record": "#ef5350",
                "pause": "#e6b422",
                "accent": "#7c8cff",
                "remote_bubble": "#1c1c1c",
                "remote_border": "#383838",
                "self_bubble": "#123524",
                "self_border": "#23633f",
            }
        return {
            "app_bg": "#f6f7f9",
            "panel": "#ffffff",
            "control": "#ffffff",
            "control_hover": "#f1f5f9",
            "disabled": "#edf0f3",
            "border": "#d7dce3",
            "subtle": "#edf0f3",
            "text": "#17202a",
            "muted_text": "#657080",
            "muted": "#8c939d",
            "selection": "#dfeeff",
            "progress_bg": "#eceff3",
            "input": "#2f7de1",
            "record": "#df4b4b",
            "pause": "#d19a00",
            "accent": "#5b6fdd",
            "remote_bubble": "#eef2f6",
            "remote_border": "#d9e0e8",
            "self_bubble": "#dcf1e5",
            "self_border": "#bfe2cd",
        }

    def changeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().changeEvent(event)
        palette_events = {
            QEvent.Type.PaletteChange,
            QEvent.Type.ApplicationPaletteChange,
        }
        if event.type() in palette_events:
            self._apply_theme()

    def resizeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().resizeEvent(event)
        if hasattr(self, "main_splitter"):
            QTimer.singleShot(0, self._restore_sidebar_width)

    def _connect_signals(self) -> None:
        self.main_splitter.splitterMoved.connect(self._schedule_sidebar_width_save)
        self._sidebar_width_save_timer.timeout.connect(self._persist_sidebar_width)
        self.start_button.clicked.connect(self._start_or_resume)
        self.pause_button.clicked.connect(self._pause_current_work)
        self.stop_button.clicked.connect(self._stop_current_work)
        self.new_dialog_button.clicked.connect(self._create_new_dialog)
        self.recognize_button.clicked.connect(self._recognize_media)
        self.rename_dialog_button.clicked.connect(self._rename_selected_dialog)
        self.delete_dialog_button.clicked.connect(self._delete_selected_dialog)
        self.dialog_list.currentItemChanged.connect(self._dialog_selection_changed)
        self.model_combo.currentTextChanged.connect(self._model_changed)
        self.account_button.clicked.connect(self._account_button_clicked)
        self.settings_button.clicked.connect(self._open_settings_dialog)
        self.export_save_button.clicked.connect(self._export_active_dialog)
        self.summary_export_save_button.clicked.connect(self._export_active_summary)
        self.prepare_summary_button.clicked.connect(self._prepare_dialog_summary)
        self.summary_edit_button.clicked.connect(self._begin_summary_edit)
        self.summary_save_button.clicked.connect(self._save_summary_edit)
        self.summary_cancel_edit_button.clicked.connect(self._cancel_summary_edit)
        self.save_edit_shortcut.activated.connect(self._save_active_edit)
        self.summary_version_combo.currentIndexChanged.connect(
            lambda *_: self._summary_version_changed()
        )
        self.chat_tab_button.clicked.connect(lambda: self._request_tab_switch(0))
        self.speakers_tab_button.clicked.connect(lambda: self._request_tab_switch(1))
        self.download_tab_button.clicked.connect(lambda: self._request_tab_switch(2))
        self.summary_tab_button.clicked.connect(lambda: self._request_tab_switch(3))
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.chat_search_input.textChanged.connect(self._on_chat_search_text_changed)
        self.chat_search_input.returnPressed.connect(self._go_to_next_chat_search_match)
        self.chat_search_previous_button.clicked.connect(
            self._go_to_previous_chat_search_match
        )
        self.chat_search_next_button.clicked.connect(self._go_to_next_chat_search_match)
        self.export_time_combo.currentIndexChanged.connect(
            lambda *_: self._export_settings_changed()
        )
        self.export_speaker_combo.currentIndexChanged.connect(
            lambda *_: self._export_settings_changed()
        )
        for checkbox in self.export_format_checkboxes.values():
            checkbox.stateChanged.connect(lambda *_: self._export_settings_changed())
        for checkbox in self.summary_export_format_checkboxes.values():
            checkbox.stateChanged.connect(
                lambda *_: self._summary_export_settings_changed()
            )
        self.signals.batch_ready.connect(self._on_batch_ready)
        self.signals.auth_completed.connect(self._on_auth_completed)
        self.signals.auth_failed.connect(self._on_auth_failed)
        self.signals.cloud_profile_loaded.connect(self._on_cloud_profile_loaded)
        self.signals.cloud_profile_failed.connect(self._on_cloud_profile_failed)
        self.signals.cloud_transcription_ready.connect(
            self._on_cloud_transcription_ready
        )
        self.signals.cloud_transcription_failed.connect(
            self._on_cloud_transcription_failed
        )
        self.signals.activity_changed.connect(self._on_activity_changed)
        self.signals.transcription_ready.connect(self._on_transcription_ready)
        self.signals.transcription_failed.connect(self._on_transcription_failed)
        self.signals.live_analysis_ready.connect(self._on_live_analysis_ready)
        self.signals.live_attributed_ready.connect(self._on_live_attributed_ready)
        self.signals.live_capture_stopped.connect(self._on_live_capture_stopped)
        self.signals.live_turn_ready.connect(self._on_live_turn_ready)
        self.signals.media_analysis_ready.connect(self._on_media_analysis_ready)
        self.signals.media_turn_ready.connect(self._on_media_turn_ready)
        self.signals.media_turn_failed.connect(self._on_media_turn_failed)
        self.signals.media_import_ready.connect(self._on_media_import_ready)
        self.signals.media_import_failed.connect(self._on_media_import_failed)
        self.signals.model_load_ready.connect(self._on_model_load_ready)
        self.signals.model_load_failed.connect(self._on_model_load_failed)
        self.signals.model_load_progress.connect(self._handle_model_load_progress)
        self.signals.parakeet_install_ready.connect(self._on_parakeet_install_ready)
        self.signals.summary_ready.connect(self._on_summary_ready)
        self.signals.summary_failed.connect(self._on_summary_failed)
        self.signals.summary_progress.connect(self._on_summary_progress)
        self.signals.summary_model_ready.connect(self._on_summary_model_ready)
        self.signals.summary_model_failed.connect(self._on_summary_model_failed)
        self.signals.processing_failed.connect(self._on_processing_failed)
        self.signals.status_changed.connect(self._set_status)
        self.rename_speaker_button.clicked.connect(self._rename_selected_speaker)
        self.merge_speakers_button.clicked.connect(self._merge_selected_speakers)
        self.delete_speaker_button.clicked.connect(self._delete_selected_speaker_label)
        self.refresh_speakers_button.clicked.connect(self._load_speakers)
        self.activity_timer = QTimer(self)
        self.activity_timer.setInterval(250)
        self.activity_timer.timeout.connect(self._refresh_activity_bars)
        self.activity_timer.start()
        self.processing_timer = QTimer(self)
        self.processing_timer.setInterval(150)
        self.processing_timer.timeout.connect(self._drain_processing_events)
        self.processing_timer.start()
        self.model_load_timer = QTimer(self)
        self.model_load_timer.setInterval(1000)
        self.model_load_timer.timeout.connect(self._refresh_model_load_status)
        self.live_drain_watchdog = QTimer(self)
        self.live_drain_watchdog.setSingleShot(True)
        self.live_drain_watchdog.setInterval(LIVE_DRAIN_STALL_TIMEOUT_MS)
        self.live_drain_watchdog.timeout.connect(self._on_live_drain_timeout)

    @Slot()
    def _refresh_tab_switch_buttons(self) -> None:
        if not hasattr(self, "tabs"):
            return
        current_index = self.tabs.currentIndex()
        buttons = (
            self.chat_tab_button,
            self.speakers_tab_button,
            self.download_tab_button,
            self.summary_tab_button,
        )
        for index, button in enumerate(buttons):
            button.setProperty("active", index == current_index)
            button.style().unpolish(button)
            button.style().polish(button)

    def _load_history(self) -> None:
        if self._active_dialog_id is None:
            self._load_dialogs(load_chat=True)
            self._load_speakers()
            return
        self._load_dialog_history()
        self._load_dialogs(select_dialog_id=self._active_dialog_id, load_chat=False)
        self._load_speakers()

    def _load_dialogs(
        self, select_dialog_id: int | None = None, load_chat: bool = True
    ) -> None:
        dialogs = self.repository.list_dialogs()
        dialog_ids = {dialog.id for dialog in dialogs}
        selected_dialog_id = select_dialog_id
        if selected_dialog_id not in dialog_ids:
            selected_dialog_id = dialogs[0].id if dialogs else None

        self._loading_dialogs = True
        self.dialog_list.clear()
        selected_row = -1
        for row, dialog in enumerate(dialogs):
            item = QListWidgetItem(self._dialog_label(dialog))
            item.setData(Qt.UserRole, dialog.id)
            self.dialog_list.addItem(item)
            if dialog.id == selected_dialog_id:
                selected_row = row
        if selected_row >= 0:
            self.dialog_list.setCurrentRow(selected_row)
        self._loading_dialogs = False

        self._active_dialog_id = selected_dialog_id
        if load_chat:
            self._load_dialog_history()
        self._update_start_enabled()

    def _dialog_label(self, dialog) -> str:
        details = self._t(f"{dialog.utterance_count} фраз")
        if dialog.last_utterance_at is not None:
            details = (
                f"{details} · "
                f"{datetime.fromtimestamp(dialog.last_utterance_at).strftime('%d.%m %H:%M')}"
            )
        return f"{dialog.title}\n{details}"

    def _load_dialog_history(self) -> None:
        # Repository refreshes may arrive from speaker repair or another
        # completed background job.  They must never replace the widget that
        # owns an active edit buffer; user navigation resolves the edit first.
        if self._edit_session is not None:
            return
        self._clear_chat()
        if self._active_dialog_id is None:
            self.chat.load([])
            self._rebuild_chat_search(reset_index=True)
            self._load_summary_versions()
            self._update_start_enabled()
            return
        self.chat.load(self.repository.list_utterances(self._active_dialog_id))
        for utterance in self.chat.utterances:
            self._append_bubble(utterance, refresh_search=False)
        self._load_summary_versions()
        self._rebuild_chat_search(reset_index=True)
        if self._chat_search_matches:
            self._scroll_to_active_chat_search_match()
        else:
            self._scroll_to_bottom()
        self._update_start_enabled()

    def _clear_chat(self) -> None:
        while self.chat_layout.count() > 1:
            item = self.chat_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._chat_bubbles_by_utterance_id.clear()
        self._chat_rows_by_utterance_id.clear()
        self._chat_search_matches = []
        self._chat_search_index = -1

    @Slot(str)
    def _on_chat_search_text_changed(self, query: str) -> None:
        self._chat_search_query = query
        self._rebuild_chat_search(reset_index=True, scroll=True)

    @Slot()
    def _go_to_next_chat_search_match(self) -> None:
        if not self._chat_search_matches:
            return
        self._chat_search_index = (
            self._chat_search_index + 1
        ) % len(self._chat_search_matches)
        self._apply_chat_search_highlights()
        self._refresh_chat_search_controls()
        self._scroll_to_active_chat_search_match()

    @Slot()
    def _go_to_previous_chat_search_match(self) -> None:
        if not self._chat_search_matches:
            return
        self._chat_search_index = (
            self._chat_search_index - 1
        ) % len(self._chat_search_matches)
        self._apply_chat_search_highlights()
        self._refresh_chat_search_controls()
        self._scroll_to_active_chat_search_match()

    def _rebuild_chat_search(
        self,
        reset_index: bool = False,
        scroll: bool = False,
    ) -> None:
        previous_match = None if reset_index else self._active_chat_search_match()
        query = self._chat_search_query
        matches: list[ChatSearchMatch] = []
        if query:
            for utterance in self.chat.utterances:
                text = utterance.text or ""
                matches.extend(
                    ChatSearchMatch(utterance.id, start, end)
                    for start, end in _find_query_ranges(text, query)
                )
        self._chat_search_matches = matches
        if not matches:
            self._chat_search_index = -1
        elif previous_match in matches:
            self._chat_search_index = matches.index(previous_match)
        else:
            self._chat_search_index = 0
        self._apply_chat_search_highlights()
        self._refresh_chat_search_controls()
        if scroll and self._chat_search_matches:
            self._scroll_to_active_chat_search_match()

    def _active_chat_search_match(self) -> ChatSearchMatch | None:
        if 0 <= self._chat_search_index < len(self._chat_search_matches):
            return self._chat_search_matches[self._chat_search_index]
        return None

    def _apply_chat_search_highlights(self) -> None:
        active_match = self._active_chat_search_match()
        for utterance_id, bubble in self._chat_bubbles_by_utterance_id.items():
            if not self._chat_search_query:
                bubble.clear_search_highlight()
                continue
            active_start = (
                active_match.start
                if active_match and active_match.utterance_id == utterance_id
                else None
            )
            bubble.set_search_highlight(self._chat_search_query, active_start)

    def _refresh_chat_search_controls(self) -> None:
        query_active = bool(self._chat_search_query)
        total = len(self._chat_search_matches)
        current = self._chat_search_index + 1 if self._chat_search_index >= 0 else 0
        self.chat_search_count_label.setText(f"{current}/{total}")
        self.chat_search_previous_button.setEnabled(total > 0)
        self.chat_search_next_button.setEnabled(total > 0)
        state = "miss" if query_active and total == 0 else ""
        self.chat_search_input.setProperty("searchState", state)
        self.chat_search_input.style().unpolish(self.chat_search_input)
        self.chat_search_input.style().polish(self.chat_search_input)

    def _scroll_to_active_chat_search_match(self) -> None:
        active_match = self._active_chat_search_match()
        if active_match is None:
            return
        row = self._chat_rows_by_utterance_id.get(active_match.utterance_id)
        if row is None:
            return
        self.scroll_area.ensureWidgetVisible(row, 0, 80)

    @Slot()
    def start_listening(self) -> None:
        if self._edit_session is not None and not self._resolve_pending_edit():
            return
        if self._listening or self._live_stopping or self._close_after_live_drain:
            return
        if self._model_loading:
            return
        if self._importing_media:
            self._show_info("Дождитесь окончания импорта медиа.")
            return
        if self._active_dialog_id is None:
            self._show_info("Создайте или выберите диалог.")
            self._update_start_enabled()
            return
        self._ensure_model_loaded_then(
            "live-записи",
            self._start_listening_after_model,
            model_size=self.transcription_settings.live_model_size,
            live_mode=True,
        )

    def _start_listening_after_model(self) -> None:
        if (
            self._listening
            or self._live_stopping
            or self._importing_media
            or self._active_dialog_id is None
        ):
            return
        try:
            self._require_live_capture_routes()
        except Exception as exc:
            logger.exception("live capture route preflight failed")
            self._show_critical(str(exc))
            return
        self._activity_by_device.clear()
        self._refresh_activity_bars()
        self._cloud_operation_active = self._cloud_processing_active()
        session_id = self._live_session.start()
        self._live_dialog_id = self._active_dialog_id
        self._live_scheduler = BoundedLiveBatchScheduler(
            session_id,
            # Cloud uploads are intentionally lossless. Local inference keeps
            # its tight latency guard, while cloud batches wait in FIFO order
            # instead of being discarded when the network is slower than capture.
            max_pending_per_device=(None if self._cloud_operation_active else 2),
        )
        self._live_echo_guard.clear()
        self._live_echo_suppressed = 0
        self._live_queue_overflow = 0
        self._live_final_latency_seconds = []
        self._live_drain_failure_message = None
        self._live_fallback_abort_pending = False
        self.live_drain_watchdog.stop()

        def captured(batch: AudioBatch, active_session_id: str = session_id) -> None:
            envelope = self._live_session.push(active_session_id, batch)
            if envelope is not None:
                self.signals.batch_ready.emit(envelope)

        try:
            self.transcription.start()
            try:
                self.audio_backend.start(
                    on_batch=captured,
                    on_status=self.signals.status_changed.emit,
                    on_activity=self.signals.activity_changed.emit,
                    device_selection=CaptureDeviceSelection(),
                )
            except TypeError as exc:
                # Older test doubles and third-party backends may still expose
                # the pre-selection callback contract.
                if "device_selection" not in str(exc):
                    raise
                self.audio_backend.start(
                    on_batch=captured,
                    on_status=self.signals.status_changed.emit,
                    on_activity=self.signals.activity_changed.emit,
                )
        except Exception as exc:
            logger.exception("failed to start listening")
            self._show_critical(str(exc))
            self._live_drain_failure_message = f"Ошибка запуска захвата: {exc}"
            self._live_stopping = True
            self._live_session.begin_stop(session_id)
            self._preloaded_model_keys.clear()
            try:
                self._stop_worker_service(self.transcription, force=True)
            except Exception:
                logger.exception("failed to stop transcription after capture start failure")
            self._start_live_capture_stop(session_id)
            self._refresh_transport_state()
            return
        self._listening = True
        self._refresh_transport_state()
        self._set_status("Прослушивание")

    def _require_live_capture_routes(self) -> None:
        """Fail closed when a built-in backend cannot expose both live routes."""

        list_devices = getattr(self.audio_backend, "list_capture_devices", None)
        if not callable(list_devices):
            # Backward compatibility for test doubles and third-party adapters.
            return
        available = list(list_devices())
        selected = select_capture_devices(available, CaptureDeviceSelection())
        selected_sources = {device.source for device in selected.values()}
        missing = [
            label
            for source, label in (("self", "микрофон"), ("remote", "системный звук"))
            if source not in selected_sources
        ]
        if missing:
            raise RuntimeError(
                "Live-режим требует два раздельных маршрута: "
                "микрофон для вашей речи и loopback/системный звук "
                "для собеседников. Не найдено: "
                + ", ".join(missing)
                + "."
            )

    @Slot()
    def stop_listening(self) -> None:
        if not self._listening:
            return
        session_id = self._live_session.session_id
        if session_id is None:
            return
        self._live_stopping = True
        self._live_session.begin_stop(session_id)
        if self._live_scheduler is not None:
            # Capture is ending: retain its final flush even when normal live
            # inference has filled the latency-bounded queue.
            self._live_scheduler.max_pending_per_device = None
        self._listening = False
        self._set_status("Останавливаю захват; сохраняю хвост реплики")
        self._refresh_transport_state()
        self.live_drain_watchdog.start()
        self._start_live_capture_stop(session_id)

    def _start_live_capture_stop(self, session_id: str) -> None:
        """Stop native capture off the GUI thread and report completion to Qt."""

        current = self._live_capture_stop_thread
        if current is not None and current.is_alive():
            return

        def stop_capture() -> None:
            error: str | None = None
            try:
                self.audio_backend.stop()
            except Exception as exc:
                logger.exception("failed to stop live audio capture")
                error = str(exc)
            if self._closing:
                return
            try:
                self.signals.live_capture_stopped.emit((session_id, error))
            except RuntimeError:
                # The Qt object may already be gone during application exit.
                logger.info("live capture stopped after Qt signal teardown")

        thread = threading.Thread(
            target=stop_capture,
            name=f"live-capture-stop-{session_id[:8]}",
            daemon=True,
        )
        self._live_capture_stop_thread = thread
        thread.start()

    @Slot(object)
    def _on_live_capture_stopped(self, payload) -> None:  # type: ignore[no-untyped-def]
        session_id, error = payload
        self._live_capture_stop_thread = None
        if self._closing or session_id != self._live_session.session_id:
            return
        if self._live_session.state is not LiveSessionState.STOPPING_CAPTURE:
            return
        if error:
            self._live_drain_failure_message = f"Ошибка остановки захвата: {error}"
        self._live_session.capture_stopped(session_id)
        self._drain_live_ingress(session_id)
        self.live_drain_watchdog.start()
        self._maybe_finish_live_drain()

    @staticmethod
    def _ordered_live_ingress(
        envelopes: tuple[LiveBatchEnvelope, ...] | list[LiveBatchEnvelope],
    ) -> list[LiveBatchEnvelope]:
        """Keep chronological groups while observing overlapping remote first."""

        chronological = sorted(
            envelopes,
            key=lambda envelope: (
                envelope.batch.started_at,
                envelope.batch.ended_at,
                0 if envelope.batch.source == "remote" else 1,
                envelope.sequence,
            ),
        )
        groups: list[list[LiveBatchEnvelope]] = []
        group_end: float | None = None
        for envelope in chronological:
            started_at = envelope.batch.started_at
            if not groups or group_end is None or started_at > group_end:
                groups.append([envelope])
                group_end = envelope.batch.ended_at
                continue
            groups[-1].append(envelope)
            group_end = max(group_end, envelope.batch.ended_at)

        ordered: list[LiveBatchEnvelope] = []
        for group in groups:
            ordered.extend(
                sorted(
                    group,
                    key=lambda envelope: (
                        0 if envelope.batch.source == "remote" else 1,
                        envelope.batch.started_at,
                        envelope.batch.ended_at,
                        envelope.batch.device_name or "",
                        envelope.sequence,
                    ),
                )
            )
        return ordered

    def _drain_live_ingress(self, session_id: str) -> None:
        envelopes = self._ordered_live_ingress(
            self._live_session.drain_ingress(session_id)
        )
        for envelope in envelopes:
            self._schedule_live_envelope(envelope)

    def _maybe_finish_live_drain(self) -> None:
        if self._live_session.state is not LiveSessionState.DRAINING:
            return
        session_id = self._live_session.session_id
        scheduler = self._live_scheduler
        if session_id is None or scheduler is None:
            return
        self._drain_live_ingress(session_id)
        if not scheduler.is_idle:
            self.live_drain_watchdog.start()
            self._set_status(
                f"Завершаю live-очередь: "
                f"{scheduler.active_count + scheduler.pending_count}"
            )
            return
        self.live_drain_watchdog.stop()
        self._live_session.finish(session_id, scheduler_idle=True)
        self._live_scheduler = None
        self._live_stopping = False
        self._live_dialog_id = None
        self._cloud_operation_active = False
        self._live_fallback_abort_pending = False
        self._activity_by_device.clear()
        self._live_echo_guard.clear()
        self._refresh_activity_bars()
        self._refresh_transport_state()
        detail = []
        if self._live_echo_suppressed:
            detail.append(f"эхо подавлено: {self._live_echo_suppressed}")
        if self._live_queue_overflow:
            detail.append(f"перегрузок: {self._live_queue_overflow}")
        if self._live_final_latency_seconds:
            ordered = sorted(self._live_final_latency_seconds)
            p50 = ordered[len(ordered) // 2]
            p95 = ordered[min(len(ordered) - 1, round((len(ordered) - 1) * 0.95))]
            detail.append(f"final p50/p95: {p50:.2f}/{p95:.2f} с")
        logger.info(
            "live session complete echo_suppressed=%s overflow=%s final_latency_seconds=%s",
            self._live_echo_suppressed,
            self._live_queue_overflow,
            self._live_final_latency_seconds,
        )
        suffix = f" · {', '.join(detail)}" if detail else ""
        failure_message = self._live_drain_failure_message
        self._live_drain_failure_message = None
        self._set_status(failure_message or f"Stopped{suffix}")
        if self._close_after_live_drain:
            # Let the current result handler finish before destroying services
            # and closing the repository it just wrote to.
            QTimer.singleShot(0, self.close)

    @Slot()
    def _on_live_drain_timeout(self) -> None:
        if not self._live_stopping:
            return
        if self._live_session.state is LiveSessionState.STOPPING_CAPTURE:
            message = (
                "Аудиодрайвер еще останавливается; "
                "новая live-сессия пока заблокирована."
            )
            logger.error(
                "live capture stop watchdog expired session=%s",
                self._live_session.session_id,
            )
            self._live_drain_failure_message = message
            self._set_status(message)
            self.live_drain_watchdog.start()
            return
        if self._live_session.state is not LiveSessionState.DRAINING:
            return
        scheduler = self._live_scheduler
        session_id = self._live_session.session_id
        if scheduler is None or session_id is None:
            return

        remaining = scheduler.active_count + scheduler.pending_count
        if self._close_after_live_drain:
            # A slow decoder must not turn an ordinary window close into an
            # implicit discard. Keep processing Qt events and saving results.
            self._set_status(
                f"Закрытие ожидает сохранения live-записи: заданий {remaining}. "
                "Обработка продолжается."
            )
            self.live_drain_watchdog.start()
            return
        message = (
            "Live-очередь не завершилась вовремя; "
            f"остановлено заданий: {remaining}. "
            "Live-модель будет загружена заново при следующем Start."
        )
        logger.error(
            "live drain watchdog expired session=%s remaining=%s",
            session_id,
            remaining,
        )
        self._live_drain_failure_message = message
        job_ids = set(self._live_envelopes_by_job)
        self._discarded_live_job_ids.update(job_ids)
        scheduler.cancel_all()

        try:
            self._stop_worker_service(self.transcription, force=True)
        except Exception:
            logger.exception("failed to force-stop timed-out live transcription")
        self._preloaded_model_keys.clear()
        try:
            self.transcription = self._new_transcription_service(
                self.transcription_settings.live_model_size,
                live_mode=True,
            )
        except Exception:
            logger.exception("failed to recreate live transcription after timeout")

        for job_id in job_ids:
            self._live_envelopes_by_job.pop(job_id, None)
            self._live_batches_by_job.pop(job_id, None)
            try:
                self._mark_job_failed(job_id, message)
            except Exception:
                logger.exception("failed to mark timed-out live job job_id=%s", job_id)
            try:
                self._finish_processing_job(job_id)
            except Exception:
                logger.exception("failed to clear timed-out live job job_id=%s", job_id)
        self._maybe_finish_live_drain()
        self._show_warning(message)
        self._set_status(message)

    @Slot(str)
    def _model_changed(self, model_size: str) -> None:
        if self._listening or self._importing_media:
            return
        self.transcription_settings = replace(
            self.transcription_settings,
            model_size=model_size,
        ).normalized()
        save_transcription_settings(self.transcription_settings)
        self._preloaded_model_keys.clear()
        self._refresh_whisper_runtime(self.transcription_settings.live_model_size)
        self._refresh_media_import_worker_limit(model_size)
        self.media_import = self._new_media_import_service(model_size)
        self._refresh_settings_summary()

    @Slot(object)
    def _on_batch_ready(self, payload) -> None:  # type: ignore[no-untyped-def]
        if getattr(self, "_closing", False):
            return
        if isinstance(payload, LiveBatchEnvelope):
            if payload.session_id != self._live_session.session_id:
                logger.info(
                    "ignoring stale live envelope session=%s sequence=%s",
                    payload.session_id,
                    payload.sequence,
                )
                return
            self._drain_live_ingress(payload.session_id)
            return
        # Backward-compatible path for tests and third-party integrations that
        # emit a raw AudioBatch. Production capture always uses an envelope.
        self._submit_live_batch(payload, envelope=None)

    def _schedule_live_envelope(self, envelope: LiveBatchEnvelope) -> None:
        if getattr(self, "_closing", False):
            return
        if getattr(self, "_live_fallback_abort_pending", False):
            logger.info(
                "dropping live envelope while local fallback is aborting "
                "session=%s sequence=%s",
                envelope.session_id,
                envelope.sequence,
            )
            return
        scheduler = self._live_scheduler
        if scheduler is None:
            return
        if envelope.batch.source == "self":
            echo = self._live_echo_guard.observe(envelope.batch)
            if echo.should_drop:
                self._live_echo_suppressed += 1
                logger.info(
                    "live echo suppressed source=%s device=%s remote=%s corr=%s lag=%s",
                    envelope.batch.source,
                    envelope.batch.device_name,
                    echo.remote_device_name,
                    echo.correlation,
                    echo.lag_seconds,
                )
                return
        scheduled = scheduler.offer(envelope)
        if scheduled.reason == "queue_full":
            self._live_queue_overflow += 1
            self._set_status(
                "Live-очередь переполнена; "
                f"пакет не обработан: {envelope.device_key}"
            )
            return
        if scheduled.accepted and envelope.batch.source == "remote":
            self._live_echo_guard.observe(envelope.batch)
        if scheduled.dispatch is not None:
            self._submit_live_batch(scheduled.dispatch.batch, scheduled.dispatch)

    def _submit_live_batch(
        self,
        batch: AudioBatch,
        envelope: LiveBatchEnvelope | None,
    ) -> None:
        fallback_target = getattr(self, "_local_fallback_target", None)
        if (
            getattr(self, "_cloud_local_fallback_pending", False)
            and fallback_target is not None
            and fallback_target[1]
        ):
            self._local_fallback_waiters.append(
                (
                    lambda batch=batch, envelope=envelope: self._submit_live_batch(
                        batch,
                        envelope,
                    ),
                    self._abort_live_local_fallback,
                )
            )
            return
        dialog_id = self._live_dialog_id or self._active_dialog_id
        if dialog_id is None:
            self.signals.transcription_failed.emit("No active dialog selected.")
            if envelope is not None:
                self._complete_live_envelope(envelope=envelope)
            return
        job_id = self._new_job_id("live")
        self._job_dialog_ids[job_id] = dialog_id
        self._job_sources[job_id] = batch.source
        if envelope is not None:
            self._live_envelopes_by_job[job_id] = envelope
        if self._cloud_routing_active() and batch.source == "self":
            self._live_batches_by_job[job_id] = batch
            self._submit_cloud_transcription(
                context="live_self",
                dialog_id=dialog_id,
                job_id=job_id,
                audio=batch,
                kind="live_batch",
            )
            return
        if batch.source == "remote":
            self._live_batches_by_job[job_id] = batch
            try:
                future = self.transcription.submit_batch_analysis(
                    batch,
                    dialog_id=dialog_id,
                    job_id=job_id,
                )
            except Exception as exc:
                logger.exception("failed to submit live analysis job_id=%s", job_id)
                self._fail_live_job(job_id, str(exc))
                return
            future.add_done_callback(
                lambda done, active_dialog_id=dialog_id: self._on_live_analysis_future_done(
                    done,
                    active_dialog_id,
                    job_id,
                )
            )
            self._set_status("Анализ голосов")
            return
        try:
            future = self.transcription.submit(batch, dialog_id=dialog_id, job_id=job_id)
        except Exception as exc:
            logger.exception("failed to submit transcription job_id=%s", job_id)
            self._fail_live_job(job_id, str(exc))
            return
        future.add_done_callback(
            lambda done, active_dialog_id=dialog_id: self._on_future_done(
                done,
                active_dialog_id,
                job_id,
            )
        )
        self._set_status("Transcribing")

    def _on_live_analysis_future_done(
        self,
        future: concurrent.futures.Future[list[SpeakerTurn]],
        dialog_id: int,
        job_id: str,
    ) -> None:
        if MainWindow._ignore_terminal_job(self, job_id):
            return
        try:
            turns = future.result()
        except Exception as exc:
            logger.exception("live analysis future failed job_id=%s", job_id)
            self._live_batches_by_job.pop(job_id, None)
            self.signals.processing_failed.emit((job_id, str(exc)))
            self.signals.transcription_failed.emit(str(exc))
        else:
            self.signals.live_analysis_ready.emit((turns, dialog_id, job_id))

    @Slot(object)
    def _on_live_analysis_ready(self, payload) -> None:  # type: ignore[no-untyped-def]
        turns, dialog_id, job_id = payload
        if MainWindow._ignore_terminal_job(self, job_id):
            self._live_batches_by_job.pop(job_id, None)
            return
        try:
            self._drain_processing_events()
            turns = self._coalesce_speaker_turns(
                job_id,
                turns,
                allow_short_neural_clusters=False,
            )
        except Exception as exc:
            logger.exception("live analysis result handling failed job_id=%s", job_id)
            self._fail_live_job(job_id, str(exc))
            return
        if not turns:
            self._live_batches_by_job.pop(job_id, None)
            self._finish_processing_job(job_id)
            self._set_status("Прослушивание" if self._listening else "Ожидание")
            return
        batch = self._live_batches_by_job.get(job_id)
        if batch is None:
            message = "Исходный live-batch не найден; результат не сохранён."
            self._fail_live_job(job_id, message)
            return
        label = f"remote: {turns[0].device_name or 'audio'}"
        if self._cloud_routing_active():
            self._submit_cloud_transcription(
                context="live_attributed",
                dialog_id=dialog_id,
                job_id=job_id,
                audio=tuple(turns),
                kind="live_batch",
            )
            return
        try:
            future = self.transcription.submit_live_attributed(
                batch,
                turns,
                dialog_id=dialog_id,
                job_id=job_id,
                label=label,
            )
        except Exception as exc:
            logger.exception("failed to submit attributed live batch job_id=%s", job_id)
            self._fail_live_job(job_id, str(exc))
            return
        future.add_done_callback(
            lambda done: self._on_live_attributed_future_done(done, job_id)
        )
        self._set_status("Transcribing")

    def _on_live_attributed_future_done(
        self,
        future: concurrent.futures.Future[list[TranscriptionResult]],
        job_id: str,
    ) -> None:
        if MainWindow._ignore_terminal_job(self, job_id):
            return
        try:
            results = future.result()
        except Exception as exc:
            logger.exception("attributed live batch failed job_id=%s", job_id)
            self.signals.live_attributed_ready.emit((job_id, None, str(exc)))
        else:
            self.signals.live_attributed_ready.emit((job_id, results, None))

    def _dialog_title_for_id(self, dialog_id: int) -> str:
        for dialog in self.repository.list_dialogs():
            if dialog.id == dialog_id:
                return dialog.title
        return f"Диалог {dialog_id}"

    def _submit_cloud_transcription(
        self,
        *,
        context: str,
        dialog_id: int,
        job_id: str,
        audio: object,
        kind: str,
        operation_key: object | None = None,
    ) -> None:
        service = self.cloud_processing
        if service is None or not self._cloud_is_authenticated():
            self.signals.cloud_transcription_failed.emit(
                (
                    context,
                    AuthError("AUTH_REQUIRED", "Требуется авторизация."),
                    dialog_id,
                    job_id,
                    audio,
                    kind,
                    operation_key,
                )
            )
            return
        title = self._dialog_title_for_id(dialog_id)

        def process() -> object:
            if isinstance(audio, tuple):
                if not audio:
                    return []
                session = service.start_transcription(
                    dialog_id,
                    title,
                    kind=kind,
                    started_at=min(item.started_at for item in audio),
                )
                try:
                    for item in audio:
                        session.submit_audio(item)
                    return session.finish()
                except Exception:
                    session.cancel_best_effort()
                    raise
            return service.transcribe_audio(
                dialog_id,
                title,
                audio,  # type: ignore[arg-type]
                kind=kind,
            )

        self._set_status("Облачная транскрибация")
        future = self._cloud_executor.submit(process)
        if (
            context == "media_turn"
            and isinstance(operation_key, tuple)
            and len(operation_key) == 2
        ):
            self._cloud_media_futures[operation_key] = future

        def completed(result: concurrent.futures.Future[object]) -> None:
            try:
                output = result.result()
            except Exception as exc:
                payload = (
                    context,
                    exc,
                    dialog_id,
                    job_id,
                    audio,
                    kind,
                    operation_key,
                )
                try:
                    self.signals.cloud_transcription_failed.emit(payload)
                except RuntimeError:
                    pass
                return
            payload = (context, output, dialog_id, job_id, operation_key)
            try:
                self.signals.cloud_transcription_ready.emit(payload)
            except RuntimeError:
                pass

        future.add_done_callback(completed)

    @Slot(object)
    def _on_cloud_transcription_ready(self, payload: object) -> None:
        context, output, dialog_id, job_id, operation_key = payload  # type: ignore[misc]
        if MainWindow._ignore_terminal_job(self, str(job_id)):
            return
        if context == "media_turn" and operation_key not in self._media_active_turns:
            logger.info(
                "ignoring stale cloud media result key=%s job_id=%s",
                operation_key,
                job_id,
            )
            return
        if context == "media_turn":
            self._cloud_media_turn_keys.discard(operation_key)
            self._cloud_media_futures.pop(operation_key, None)
        self._load_cloud_profile()
        if context == "live_attributed":
            self._on_live_attributed_ready((job_id, output, None))
            return
        if context == "media_turn":
            key = operation_key
            generation = self._media_turn_submission_generation.get(key, 0)
            self._on_media_turn_ready((key, generation, output))
            return
        self._live_batches_by_job.pop(str(job_id), None)
        self._on_transcription_ready((output, dialog_id, job_id))

    @Slot(object)
    def _on_cloud_transcription_failed(self, payload: object) -> None:
        context, error, dialog_id, job_id, audio, kind, operation_key = payload  # type: ignore[misc]
        if MainWindow._ignore_terminal_job(self, str(job_id)):
            return
        if context == "media_turn" and operation_key not in self._media_active_turns:
            logger.info(
                "ignoring stale cloud media failure key=%s job_id=%s",
                operation_key,
                job_id,
            )
            return
        if context == "media_turn":
            self._cloud_media_turn_keys.discard(operation_key)
            self._cloud_media_futures.pop(operation_key, None)
        should_authenticate = bool(
            getattr(error, "should_offer_authentication", False)
        )
        if should_authenticate:
            self._cloud_operation_active = False
            self._set_processing_location(PROCESSING_LOCAL)
            self._show_warning(
                "Сессия авторизации истекла. Текущая операция "
                "продолжится локально. После её завершения войдите снова."
            )
        use_local = self.processing_settings.location == PROCESSING_LOCAL
        if not use_local:
            use_local = self._offer_local_processing(
                error,
                action=(
                    "распознавание файла"
                    if context == "media_turn"
                    else "транскрибацию"
                ),
            )
        if not use_local:
            if context == "media_turn":
                key = operation_key
                generation = self._media_turn_submission_generation.get(key, 0)
                self._on_media_turn_failed((key, generation, str(error), False))
            else:
                self._fail_live_job(str(job_id), str(error))
            return
        model_size = (
            self.transcription_settings.model_size
            if context == "media_turn"
            else self.transcription_settings.live_model_size
        )
        self._queue_cloud_audio_local_fallback(
            context=context,
            dialog_id=int(dialog_id),
            job_id=str(job_id),
            audio=audio,
            operation_key=operation_key,
            model_size=model_size,
            live_mode=context != "media_turn",
        )

    def _queue_cloud_audio_local_fallback(
        self,
        *,
        context: str,
        dialog_id: int,
        job_id: str,
        audio: object,
        operation_key: object | None,
        model_size: str,
        live_mode: bool,
    ) -> None:
        if MainWindow._ignore_terminal_job(self, job_id):
            return
        if context == "media_turn" and operation_key not in self._media_active_turns:
            return

        runtime = self._runtime_for_model(model_size)
        key = self._model_key(model_size, runtime)

        def submit() -> None:
            if MainWindow._ignore_terminal_job(self, job_id):
                return
            if (
                context == "media_turn"
                and operation_key not in self._media_active_turns
            ):
                return
            self._submit_cloud_audio_locally(
                context=context,
                dialog_id=dialog_id,
                job_id=job_id,
                audio=audio,
                operation_key=operation_key,
            )

        def reject(message: str) -> None:
            self._fail_cloud_audio_local_fallback(
                context=context,
                job_id=job_id,
                operation_key=operation_key,
                message=message,
            )

        if self._local_model_is_ready(model_size, runtime, live_mode=live_mode):
            submit()
            return

        target = (key, live_mode)
        if getattr(self, "_cloud_local_fallback_pending", False):
            if target != self._local_fallback_target:
                reject("Другая локальная модель уже подготавливается.")
                return
            self._local_fallback_waiters.append((submit, reject))
            return

        # Publish the pending transition before entering the confirmation
        # dialog. Its nested Qt event loop may deliver another cloud failure or
        # a final capture batch while the user is deciding.
        self._cloud_local_fallback_pending = True
        self._local_fallback_target = target
        self._local_fallback_waiters = [(submit, reject)]
        self._pending_after_model_load = self._run_local_fallback_waiters
        self._pending_model_load_failure = self._fail_local_fallback_waiters

        # A cloud live scheduler is intentionally unbounded. Stop capture
        # before a potentially long local download so audio cannot accumulate
        # indefinitely. Already accepted envelopes are drained after preload.
        if live_mode and self._listening:
            self.stop_listening()

        try:
            confirmed = self._confirm_model_load(
                model_size,
                runtime,
                "локального продолжения транскрибации",
                live_mode=live_mode,
            )
        except Exception as exc:
            logger.exception("failed to confirm local fallback model load")
            self._reject_pending_model_load(str(exc))
            return
        if not confirmed:
            self._reject_pending_model_load(
                "Подготовка локальной модели отменена пользователем."
            )
            return
        if (
            not self._cloud_local_fallback_pending
            or self._local_fallback_target != target
            or not self._local_fallback_waiters
        ):
            return
        self._begin_model_load(model_size, runtime, key, live_mode=live_mode)

    def _run_local_fallback_waiters(self) -> None:
        waiters = list(self._local_fallback_waiters)
        self._local_fallback_waiters.clear()
        self._cloud_local_fallback_pending = False
        self._local_fallback_target = None
        self._pending_after_model_load = None
        self._pending_model_load_failure = None
        for submit, reject in waiters:
            try:
                submit()
            except Exception as exc:
                logger.exception("failed to submit queued local fallback")
                try:
                    reject(str(exc))
                except Exception:
                    logger.exception("failed to reject queued local fallback")

    def _fail_local_fallback_waiters(self, message: str) -> None:
        waiters = list(self._local_fallback_waiters)
        self._local_fallback_waiters.clear()
        self._cloud_local_fallback_pending = False
        self._local_fallback_target = None
        self._pending_after_model_load = None
        self._pending_model_load_failure = None
        for _submit, reject in waiters:
            try:
                reject(message)
            except Exception:
                logger.exception("failed to reject queued local fallback")

    def _reject_pending_model_load(self, message: str) -> None:
        reject = self._pending_model_load_failure
        self._pending_after_model_load = None
        self._pending_model_load_failure = None
        if reject is not None:
            reject(message)
            return
        self._local_fallback_waiters.clear()
        self._cloud_local_fallback_pending = False
        self._local_fallback_target = None

    def _fail_cloud_audio_local_fallback(
        self,
        *,
        context: str,
        job_id: str,
        operation_key: object | None,
        message: str,
    ) -> None:
        if MainWindow._ignore_terminal_job(self, job_id):
            return
        detail = str(message).strip() or "неизвестная ошибка модели"
        detail = f"Локальная транскрибация недоступна: {detail}"
        if context != "media_turn":
            self._abort_live_local_fallback(detail)
            return
        if operation_key not in self._media_active_turns:
            return
        self._media_import_stop_reason = detail
        self._import_stop_requested = True
        self._media_turn_queue = []
        self._finish_media_import(stopped=True)

    def _abort_live_local_fallback(self, message: str) -> None:
        if getattr(self, "_closing", False) or getattr(
            self,
            "_live_fallback_abort_pending",
            False,
        ):
            return
        detail = str(message).strip() or "Локальная транскрибация недоступна."
        if not detail.startswith("Локальная транскрибация"):
            detail = f"Локальная транскрибация недоступна: {detail}"
        self._live_fallback_abort_pending = True
        self._live_drain_failure_message = detail
        if self._listening:
            self.stop_listening()
        elif self._live_session.state is LiveSessionState.STOPPING_CAPTURE:
            self.live_drain_watchdog.start()

        scheduler = self._live_scheduler
        if scheduler is not None:
            scheduler.cancel_all()
        job_ids = set(self._live_envelopes_by_job)
        job_ids.update(self._live_batches_by_job)
        for active_job_id in job_ids:
            self._discarded_live_job_ids.add(active_job_id)
            # The scheduler was already emptied, so do not ask
            # _finish_processing_job() to complete its former envelope.
            self._live_envelopes_by_job.pop(active_job_id, None)
            try:
                self._mark_job_failed(active_job_id, detail)
            except Exception:
                logger.exception(
                    "failed to mark aborted local fallback job=%s",
                    active_job_id,
                )
            try:
                self._finish_processing_job(active_job_id)
            except Exception:
                logger.exception(
                    "failed to finish aborted local fallback job=%s",
                    active_job_id,
                )
        self._set_status(detail)
        self._maybe_finish_live_drain()

    def _submit_cloud_audio_locally(
        self,
        *,
        context: str,
        dialog_id: int,
        job_id: str,
        audio: object,
        operation_key: object | None,
    ) -> None:
        if MainWindow._ignore_terminal_job(self, job_id):
            return
        if context == "media_turn" and operation_key not in self._media_active_turns:
            return
        if context == "live_self":
            self._live_batches_by_job.pop(job_id, None)
            try:
                future = self.transcription.submit(
                    audio,
                    dialog_id=dialog_id,
                    job_id=job_id,
                )
            except Exception as exc:
                self._fail_live_job(job_id, str(exc))
                return
            future.add_done_callback(
                lambda done: self._on_future_done(
                    done,
                    dialog_id,
                    job_id,
                )
            )
            return
        if context == "live_attributed":
            batch = self._live_batches_by_job.get(job_id)
            turns = list(audio) if isinstance(audio, tuple) else []
            if batch is None or not turns:
                self._fail_live_job(
                    job_id,
                    "Исходный live-batch недоступен для локального fallback.",
                )
                return
            try:
                future = self.transcription.submit_live_attributed(
                    batch,
                    turns,
                    dialog_id=dialog_id,
                    job_id=job_id,
                    label=f"remote: {turns[0].device_name or 'audio'}",
                )
            except Exception as exc:
                self._fail_live_job(job_id, str(exc))
                return
            future.add_done_callback(
                lambda done: self._on_live_attributed_future_done(
                    done,
                    job_id,
                )
            )
            return
        self._retry_media_turn_locally(operation_key)

    @Slot(object)
    def _on_live_attributed_ready(self, payload) -> None:  # type: ignore[no-untyped-def]
        job_id, results, error = payload
        if MainWindow._ignore_terminal_job(self, job_id):
            self._live_batches_by_job.pop(job_id, None)
            return
        self._live_batches_by_job.pop(job_id, None)
        dialog_id = self._job_dialog_ids.get(job_id)
        if error is not None or results is None:
            message = str(error or "Live transcription failed.")
            self._fail_live_job(job_id, message)
            return
        materialized = [result for result in results if result.text]
        total_results = len(materialized)
        try:
            if dialog_id is None:
                raise RuntimeError("Live dialog was closed before results were saved.")
            cluster_assignments = self._job_speaker_assignments.get(job_id, {})
            assigned_results = [
                replace(
                    result,
                    assigned_speaker_id=(
                        cluster_assignments.get(result.local_cluster_id)
                        if result.local_cluster_id is not None
                        and cluster_assignments.get(result.local_cluster_id) is not None
                        else result.assigned_speaker_id
                    ),
                )
                for result in materialized
            ]
            previous_progress = self._processing_jobs.get(job_id)
            if previous_progress is not None:
                self._processing_jobs[job_id] = ProcessingProgress(
                    job_id=job_id,
                    kind=previous_progress.kind,
                    stage="saving",
                    completed_units=total_results,
                    total_units=total_results,
                    percent=max(previous_progress.progress_percent, 95),
                    label=previous_progress.label,
                    detail=f"{total_results}/{total_results}",
                    updated_at=time.time(),
                )
                self._refresh_processing_progress()
            # One repository transaction is intentional here.  A timed-word
            # live decode may return any number of attributed utterances; none
            # of them may become visible if a later insert in the batch fails.
            utterances = self.repository.insert_media_results(
                assigned_results,
                dialog_id,
                allow_short_neural_clusters=False,
                run_repairs=True,
            )
            if dialog_id == self._active_dialog_id:
                for utterance in utterances:
                    self.chat.append(utterance)
                    self._append_bubble(utterance)
                self._scroll_to_bottom()
            self._load_dialogs(
                select_dialog_id=self._active_dialog_id,
                load_chat=False,
            )
            self._load_speakers()
            self._finish_processing_job(job_id)
            self._set_status("Прослушивание" if self._listening else "Ожидание")
        except Exception as exc:
            logger.exception("live attributed result persistence failed job_id=%s", job_id)
            self._fail_live_job(job_id, str(exc))
            return

    def _fail_live_job(self, job_id: str, message: str) -> None:
        if MainWindow._ignore_terminal_job(self, job_id):
            return
        self._live_batches_by_job.pop(job_id, None)
        try:
            self._mark_job_failed(job_id, message)
        except Exception:
            logger.exception("failed to mark live job failed job_id=%s", job_id)
        finally:
            try:
                self._finish_processing_job(job_id)
            except Exception:
                logger.exception("failed to finish live job job_id=%s", job_id)
        self.signals.transcription_failed.emit(message)

    def _on_live_turns_future_done(
        self,
        future: concurrent.futures.Future[list[TranscriptionResult]],
        job_id: str,
        total_turns: int,
    ) -> None:
        if MainWindow._ignore_terminal_job(self, job_id):
            return
        try:
            results = future.result()
            if len(results) != total_turns:
                raise RuntimeError(
                    "Parakeet live batch did not return one result per turn."
                )
        except Exception as exc:
            logger.exception("live turn batch failed job_id=%s", job_id)
            for index in range(1, total_turns + 1):
                payload = (
                    ((job_id, index), None, str(exc))
                    if index == 1
                    else ((job_id, index), None)
                )
                self.signals.live_turn_ready.emit(payload)
            return
        for index, result in enumerate(results, start=1):
            self.signals.live_turn_ready.emit(((job_id, index), result))

    def _on_live_turn_future_done(
        self,
        future: concurrent.futures.Future[TranscriptionResult],
        key: tuple[str, int],
    ) -> None:
        if MainWindow._ignore_terminal_job(self, key[0]):
            return
        try:
            result = future.result()
        except Exception as exc:
            logger.exception("live turn future failed key=%s", key)
            self.signals.live_turn_ready.emit((key, None, str(exc)))
        else:
            self.signals.live_turn_ready.emit((key, result))

    @Slot(object)
    def _on_live_turn_ready(self, payload) -> None:  # type: ignore[no-untyped-def]
        key, result, *error_parts = payload
        if MainWindow._ignore_terminal_job(self, key[0]):
            return
        if key not in self._live_active_turns:
            return
        self._live_active_turns.discard(key)
        self._drain_processing_events()
        job_id, turn_index = key
        dialog_id = self._job_dialog_ids.get(job_id)
        total_turns = self._live_turn_total_by_job.get(job_id, 1)
        if result is not None and dialog_id is not None:
            self._handle_transcribed_turn(
                TranscribedTurnResult(
                    job_id=job_id,
                    dialog_id=dialog_id,
                    result=result,
                    file_index=None,
                    turn_index=turn_index,
                    total_turns=total_turns,
                )
            )
        else:
            self._mark_turn_terminal(job_id, turn_index, total_turns)
            if error_parts:
                message = str(error_parts[0])
                self._mark_job_failed(job_id, message)
                self.signals.transcription_failed.emit(message)
        done_count = self._live_turn_done_by_job.get(job_id, 0) + 1
        self._live_turn_done_by_job[job_id] = done_count
        if done_count >= total_turns:
            if dialog_id is not None:
                self._finalize_dialog_speakers(dialog_id, job_id)
            self._finish_processing_job(job_id)
            self._set_status("Прослушивание" if self._listening else "Ожидание")

    @Slot(object)
    def _on_activity_changed(self, activity: ActivityUpdate) -> None:
        if getattr(self, "_closing", False):
            return
        self._activity_by_device[(activity.source, activity.device_name)] = activity
        self._refresh_activity_bars()

    def _on_future_done(
        self,
        future: concurrent.futures.Future,
        dialog_id: int,
        job_id: str | None = None,
    ) -> None:
        if MainWindow._ignore_terminal_job(self, job_id):
            return
        try:
            result = future.result()
        except Exception as exc:
            logger.exception("transcription future failed job_id=%s", job_id)
            if job_id is not None:
                self.signals.processing_failed.emit((job_id, str(exc)))
            self.signals.transcription_failed.emit(str(exc))
        else:
            self.signals.transcription_ready.emit((result, dialog_id, job_id))

    @Slot(object)
    def _on_transcription_ready(self, payload) -> None:  # type: ignore[no-untyped-def]
        if len(payload) == 3:
            output, dialog_id, job_id = payload
        else:
            output, dialog_id = payload
            job_id = None
        if MainWindow._ignore_terminal_job(self, job_id):
            return
        is_live_job = (
            job_id is not None and job_id in self._live_envelopes_by_job
        )
        try:
            self._drain_processing_events()
            failed = self._processing_jobs.get(job_id) if job_id is not None else None
            if is_live_job and failed is not None and failed.stage == "failed":
                message = failed.detail or "Live transcription could not be saved."
                self._finish_processing_job(job_id)
                self._set_status(f"Ошибка сохранения live: {message}")
                return
            if job_id is not None and job_id in self._streamed_job_ids:
                self._finish_processing_job(job_id)
                self._set_status("Прослушивание" if self._listening else "Ожидание")
                return
            results = output if isinstance(output, list) else [output]
            results = [result for result in results if result.text]
            if not results:
                if job_id is not None:
                    self._finish_processing_job(job_id)
                self._set_status("Прослушивание" if self._listening else "Ожидание")
                return
            if len(results) > 1 or any(result.local_cluster_id is not None for result in results):
                utterances = self.repository.insert_media_results(
                    results,
                    dialog_id,
                    allow_short_neural_clusters=False,
                )
            else:
                utterances = [self.repository.insert(results[0], dialog_id)]
            if dialog_id == self._active_dialog_id:
                for utterance in utterances:
                    self.chat.append(utterance)
                    self._append_bubble(utterance)
                self._scroll_to_bottom()
            self._load_dialogs(select_dialog_id=self._active_dialog_id, load_chat=False)
            self._load_speakers()
            if job_id is not None:
                self._finish_processing_job(job_id)
            self._set_status("Прослушивание" if self._listening else "Ожидание")
        except Exception as exc:
            if not is_live_job or job_id is None:
                raise
            logger.exception("self live result handling failed job_id=%s", job_id)
            self._fail_live_job(job_id, str(exc))

    @Slot(str)
    def _on_transcription_failed(self, message: str) -> None:
        if getattr(self, "_closing", False):
            return
        self._set_status("Transcription error")
        self._show_warning(message)

    @Slot(object)
    def _on_media_import_ready(self, payload) -> None:  # type: ignore[no-untyped-def]
        if getattr(self, "_closing", False):
            return
        self._drain_processing_events()
        item, result = payload
        self._media_import_done_count += 1
        self._media_import_warnings.extend(result.warnings)
        self._media_import_completed_weight += self._media_item_weight(item)
        if item.job_id is not None and item.job_id in self._streamed_job_ids:
            utterances = []
        else:
            try:
                utterances = self.repository.insert_media_results(result.results, item.dialog_id)
            except Exception as exc:
                self._media_import_warnings.append(f"{item.relative_path.as_posix()}: {exc}")
                utterances = []
        if item.dialog_id == self._active_dialog_id:
            for utterance in utterances:
                self.chat.append(utterance)
                self._append_bubble(utterance)

        if item.dialog_id == self._active_dialog_id and utterances:
            self._scroll_to_bottom()
        if self._media_import_single_dialog:
            self._media_import_timeline_offset += max(0.0, result.duration_seconds)

        self._load_dialogs(select_dialog_id=self._active_dialog_id, load_chat=False)
        self._load_speakers()
        self._update_media_import_progress("сохранение")
        if item.job_id is not None:
            self._finish_processing_job(item.job_id)
        self._submit_next_media_file()

    @Slot(object)
    def _on_media_import_failed(self, payload) -> None:  # type: ignore[no-untyped-def]
        if getattr(self, "_closing", False):
            return
        self._drain_processing_events()
        item, message = payload
        current = self._media_import_current_item
        if (
            current is None
            or current.job_id is None
            or item.job_id != current.job_id
        ):
            logger.info("ignoring orphan media failure job_id=%s", item.job_id)
            return
        logger.error(
            "media import failed file=%s job_id=%s message=%s",
            item.relative_path.as_posix(),
            item.job_id,
            message,
        )
        self._media_import_done_count += 1
        self._media_import_completed_weight += self._media_item_weight(item)
        self._media_import_warnings.append(f"{item.relative_path.as_posix()}: {message}")
        self._load_dialogs(select_dialog_id=self._active_dialog_id, load_chat=False)
        if item.job_id is not None:
            self._mark_job_failed(item.job_id, message)
        self._submit_next_media_file()

    @Slot(object)
    def _on_processing_failed(self, payload) -> None:  # type: ignore[no-untyped-def]
        job_id, message = payload
        if job_id:
            value = str(job_id)
            if MainWindow._ignore_terminal_job(self, value):
                return
            if value in self._live_envelopes_by_job:
                try:
                    self._mark_job_failed(value, str(message))
                except Exception:
                    logger.exception("failed to mark live processing failure job_id=%s", value)
                finally:
                    try:
                        self._finish_processing_job(value)
                    except Exception:
                        logger.exception(
                            "failed to finish live processing failure job_id=%s",
                            value,
                        )
                return
            self._mark_job_failed(value, str(message))

    @Slot(str)
    def _set_status(self, message: str) -> None:
        self.status_label.setText(self._t(message))

    def _cloud_is_authenticated(self) -> bool:
        auth_client = getattr(self, "auth_client", None)
        return bool(auth_client is not None and auth_client.is_authenticated)

    def _cloud_processing_active(self) -> bool:
        return bool(
            getattr(
                getattr(self, "processing_settings", None),
                "location",
                PROCESSING_LOCAL,
            )
            == PROCESSING_CLOUD
            and not bool(getattr(self, "_auth_in_progress", False))
            and MainWindow._cloud_is_authenticated(self)
            and getattr(self, "cloud_processing", None) is not None
        )

    def _cloud_routing_active(self) -> bool:
        if self._listening or self._live_stopping or self._importing_media:
            return bool(self._cloud_operation_active)
        return self._cloud_processing_active()

    @Slot()
    def _restore_cloud_session(self) -> None:
        if self._closing or self.auth_client is None or self._auth_in_progress:
            self._update_account_button()
            return
        self._auth_in_progress = True
        self._update_account_button()
        self._refresh_transport_state()
        future = self._cloud_executor.submit(self.auth_client.restore)
        future.add_done_callback(
            lambda completed: self._emit_auth_future(completed, prompt_switch=False)
        )

    @Slot()
    def _account_button_clicked(self) -> None:
        if self._cloud_is_authenticated():
            self._show_account_dialog()
            return
        self._start_cloud_login(prompt_switch=True)

    def _start_cloud_login(self, *, prompt_switch: bool) -> None:
        if self._closing or self._auth_in_progress:
            return
        if self._is_busy():
            self._show_info("Завершите текущую обработку перед входом.")
            return
        if self.auth_client is None:
            detail = self._cloud_config_error or self._t(
                "Облачная авторизация недоступна в этой сборке."
            )
            self._show_warning(str(detail))
            return
        self._pending_cloud_switch = bool(prompt_switch)
        self._auth_in_progress = True
        self._set_status("Ожидание авторизации в браузере")
        self._update_account_button()
        self._refresh_transport_state()
        future = self._cloud_executor.submit(self.auth_client.login)
        future.add_done_callback(
            lambda completed: self._emit_auth_future(completed, prompt_switch=True)
        )

    def _emit_auth_future(
        self,
        future: concurrent.futures.Future[object],
        *,
        prompt_switch: bool,
    ) -> None:
        try:
            session = future.result()
        except Exception as exc:
            try:
                self.signals.auth_failed.emit((exc, prompt_switch))
            except RuntimeError:
                pass
            return
        try:
            self.signals.auth_completed.emit((session, prompt_switch))
        except RuntimeError:
            pass

    @Slot(object)
    def _on_auth_completed(self, payload: object) -> None:
        if getattr(self, "_closing", False):
            return
        self._auth_in_progress = False
        session, requested_prompt = (
            payload if isinstance(payload, tuple) and len(payload) == 2 else (payload, False)
        )
        self._update_account_button()
        self._refresh_transport_state()
        if session is None or not self._cloud_is_authenticated():
            if self.processing_settings.location == PROCESSING_CLOUD:
                self._set_processing_location(PROCESSING_LOCAL)
            self._set_status("Ожидание")
            return
        self._auth_generation = getattr(self, "_auth_generation", 0) + 1
        session_user = getattr(session, "user", None)
        subject = str(getattr(session_user, "subject", "") or "").strip()
        if subject and self.cloud_processing is not None:
            self.cloud_processing.account_key = subject
        self._set_status("Авторизация выполнена")
        self._refresh_settings_summary()
        self._load_cloud_profile()
        should_prompt = bool(requested_prompt or self._pending_cloud_switch)
        self._pending_cloud_switch = False
        if (
            should_prompt
            and self.processing_settings.location != PROCESSING_CLOUD
            and self._confirm(
                "Авторизация выполнена. Использовать облачную обработку "
                "транскрибации и саммери?"
            )
        ):
            self._set_processing_location(PROCESSING_CLOUD)
        storage_warning = getattr(session, "storage_warning", None)
        if storage_warning:
            self._show_info(
                "Безопасное системное хранилище недоступно. "
                "Авторизация сохранена только до закрытия приложения."
            )

    @Slot(object)
    def _on_auth_failed(self, error: object) -> None:
        if self._closing:
            return
        interactive = True
        if isinstance(error, tuple) and len(error) == 2:
            error, interactive = error
        self._auth_in_progress = False
        self._pending_cloud_switch = False
        self._update_account_button()
        self._refresh_transport_state()
        if not interactive:
            logger.warning("cloud session restore failed: %s", error)
            self._set_status("Облако недоступно · локальный режим")
            self._refresh_settings_summary()
            return
        self._set_status("Авторизация не выполнена")
        message = getattr(error, "message", None) or str(error)
        code = getattr(error, "code", "")
        if code == "AUTHORIZATION_DENIED":
            message = "Авторизация отменена. Локальная обработка остаётся активной."
        self._show_warning(str(message))

    def _load_cloud_profile(self, *, force: bool = False) -> None:
        if (
            self._closing
            or self.cloud_api is None
            or not self._cloud_is_authenticated()
        ):
            return
        if self._cloud_profile_loading:
            return
        if not force and time.monotonic() - self._cloud_profile_loaded_at < 5.0:
            return
        self._cloud_profile_loading = True
        generation = self._auth_generation
        session = self.auth_client.session if self.auth_client is not None else None
        subject = str(getattr(getattr(session, "user", None), "subject", "") or "")
        future = self._cloud_executor.submit(self.cloud_api.request, "GET", "/v1/me")

        def completed(result: concurrent.futures.Future[object]) -> None:
            try:
                payload = result.result()
            except Exception as exc:
                try:
                    self.signals.cloud_profile_failed.emit(
                        (generation, subject, exc)
                    )
                except RuntimeError:
                    pass
                return
            try:
                self.signals.cloud_profile_loaded.emit(
                    (generation, subject, payload)
                )
            except RuntimeError:
                pass

        future.add_done_callback(completed)

    @Slot(object)
    def _on_cloud_profile_loaded(self, payload: object) -> None:
        if self._closing:
            return
        if isinstance(payload, tuple) and len(payload) == 3:
            generation, subject, payload = payload
            if not self._cloud_profile_response_is_current(generation, subject):
                self._cloud_profile_loading = False
                if self._cloud_is_authenticated():
                    QTimer.singleShot(
                        0,
                        lambda: self._load_cloud_profile(force=True),
                    )
                return
        self._cloud_profile_loading = False
        self._cloud_profile_loaded_at = time.monotonic()
        self._cloud_profile = dict(payload) if isinstance(payload, dict) else {}
        self._update_account_button()

    @Slot(object)
    def _on_cloud_profile_failed(self, error: object) -> None:
        if self._closing:
            return
        if isinstance(error, tuple) and len(error) == 3:
            generation, subject, error = error
            if not self._cloud_profile_response_is_current(generation, subject):
                self._cloud_profile_loading = False
                if self._cloud_is_authenticated():
                    QTimer.singleShot(
                        0,
                        lambda: self._load_cloud_profile(force=True),
                    )
                return
        self._cloud_profile_loading = False
        logger.warning("failed to load cloud profile: %s", error)
        if getattr(error, "status_code", None) == 401:
            self._cloud_operation_active = False
            self._set_processing_location(PROCESSING_LOCAL)
            self._auth_generation = getattr(self, "_auth_generation", 0) + 1
            self._cloud_profile = {}
            self._cloud_profile_loaded_at = 0.0
            if self.auth_client is not None:
                self._auth_in_progress = True
                future = self._cloud_executor.submit(self.auth_client.logout)
                future.add_done_callback(
                    lambda completed: self._emit_auth_future(
                        completed,
                        prompt_switch=False,
                    )
                )
            self._update_account_button()
            self._refresh_transport_state()

    def _cloud_profile_response_is_current(
        self,
        generation: object,
        subject: object,
    ) -> bool:
        if generation != getattr(self, "_auth_generation", 0):
            return False
        session = self.auth_client.session if self.auth_client is not None else None
        current_subject = str(
            getattr(getattr(session, "user", None), "subject", "") or ""
        )
        return str(subject) == current_subject

    def _update_account_button(self) -> None:
        if not hasattr(self, "account_button"):
            return
        if self._auth_in_progress:
            self.account_button.setText(self._t("… Вход"))
            self.account_button.setEnabled(False)
            return
        self.account_button.setEnabled(True)
        if not self._cloud_is_authenticated():
            self.account_button.setText(self._t("Войти"))
            self.account_button.setToolTip(self._t("Войти в аккаунт"))
            return
        claims = self._cloud_profile.get("claims")
        preferred = ""
        if isinstance(claims, dict):
            preferred = str(
                claims.get("preferred_username")
                or claims.get("name")
                or ""
            ).strip()
        self.account_button.setText("👤")
        self.account_button.setToolTip(
            self._t(f"Аккаунт: {preferred}" if preferred else "Открыть аккаунт")
        )

    @Slot()
    def _show_account_dialog(self) -> None:
        if not self._cloud_is_authenticated():
            self._start_cloud_login(prompt_switch=True)
            return
        dialog = self._make_popup_dialog()
        dialog.setObjectName("accountDialog")
        dialog.setWindowTitle(self._t("Аккаунт"))
        layout = self._make_popup_layout(dialog)
        title = QLabel(self._t("Профиль пользователя"))
        title.setObjectName("sectionTitle")
        layout.addWidget(title)

        claims = self._cloud_profile.get("claims")
        claims = claims if isinstance(claims, dict) else {}
        session = self.auth_client.session if self.auth_client is not None else None
        session_user = getattr(session, "user", None)
        name = str(
            claims.get("name")
            or claims.get("preferred_username")
            or getattr(session_user, "name", "")
            or self._t("Пользователь")
        )
        email = str(claims.get("email") or getattr(session_user, "email", "") or "—")
        usage = self._cloud_profile.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        entitlement = str(
            usage.get("entitlement")
            or self._cloud_profile.get("entitlement")
            or "—"
        )
        remaining = usage.get("tokens_remaining")
        if "tokens_remaining" not in usage:
            remaining_label = "—"
        elif remaining is None:
            remaining_label = self._t("Без ограничений")
        else:
            remaining_label = str(remaining)
        profile_form = QFormLayout()
        profile_form.addRow(self._t("Имя"), self._make_popup_label(name))
        profile_form.addRow(self._t("Email"), self._make_popup_label(email))
        profile_form.addRow(self._t("Тариф"), self._make_popup_label(entitlement))
        profile_form.addRow(
            self._t("Осталось токенов"),
            self._make_popup_label(remaining_label),
        )
        layout.addLayout(profile_form)
        if not self._cloud_profile:
            hint = self._make_popup_label(self._t("Данные аккаунта загружаются…"))
            hint.setObjectName("settingsHint")
            layout.addWidget(hint)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.button(QDialogButtonBox.Close).setText(self._t("Закрыть"))
        logout_button = buttons.addButton(
            self._t("Выйти"), QDialogButtonBox.DestructiveRole
        )
        logout_button.setObjectName("logoutButton")
        logout_button.setEnabled(not self._is_busy())
        if self._is_busy():
            logout_button.setToolTip(
                self._t("Завершите текущую обработку перед выходом")
            )
        buttons.rejected.connect(dialog.reject)
        buttons.button(QDialogButtonBox.Close).clicked.connect(dialog.reject)
        logout_button.clicked.connect(dialog.accept)
        layout.addWidget(buttons)
        accepted = bool(self._exec_popup(dialog))
        if accepted and not self._is_busy():
            self._logout_cloud_account()

    def _logout_cloud_account(self) -> None:
        if self.auth_client is None:
            return
        self._set_processing_location(PROCESSING_LOCAL)
        self._auth_generation = getattr(self, "_auth_generation", 0) + 1
        self._cloud_profile = {}
        self._cloud_profile_loaded_at = 0.0
        auth_client = self.auth_client
        self._auth_in_progress = True
        future = self._cloud_executor.submit(auth_client.logout)
        future.add_done_callback(
            lambda completed: self._emit_auth_future(completed, prompt_switch=False)
        )
        self._update_account_button()
        self._refresh_transport_state()
        self._set_status("Выход из аккаунта…")

    def _set_processing_location(self, location: str) -> None:
        normalized = ProcessingSettings(location=location).normalized()
        self.processing_settings = normalized
        save_processing_settings(normalized)
        self._refresh_settings_summary()

    def _offer_local_processing(self, error: object, *, action: str) -> bool:
        code = str(getattr(error, "code", "") or "")
        message = str(getattr(error, "message", None) or error)
        quota_failure = code in {
            "MONTHLY_AUDIO_QUOTA_EXCEEDED",
            "MONTHLY_SUMMARY_TOKEN_QUOTA_EXCEEDED",
            "REMOTE_CREDITS_EXHAUSTED",
        }
        lead = (
            "Лимит облачной обработки исчерпан."
            if quota_failure
            else f"Облачная обработка недоступна: {message}"
        )
        if quota_failure and hasattr(self, "_load_cloud_profile"):
            self._load_cloud_profile(force=True)
        if not self._confirm(
            f"{lead}\n\nПродолжить {action} локально?"
        ):
            return False
        self._cloud_operation_active = False
        self._set_processing_location(PROCESSING_LOCAL)
        self._set_status("Включена локальная обработка")
        return True

    def _show_info(self, message: str) -> None:
        self._show_message(QMessageBox.Information, message)

    def _show_warning(self, message: str) -> None:
        self._show_message(QMessageBox.Warning, message)

    def _show_critical(self, message: str) -> None:
        self._show_message(QMessageBox.Critical, message)

    def _show_message(self, icon, message: str) -> None:  # type: ignore[no-untyped-def]
        dialog = self._make_popup_dialog()
        layout = self._make_popup_layout(dialog)
        message_label = self._make_popup_label(message)
        layout.addWidget(message_label, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok)
        buttons.button(QDialogButtonBox.Ok).setText("OK")
        buttons.accepted.connect(dialog.accept)
        layout.addWidget(buttons)
        self._exec_popup(dialog)

    def _confirm(self, message: str) -> bool:
        dialog = self._make_popup_dialog()
        layout = self._make_popup_layout(dialog)
        layout.addWidget(self._make_popup_label(message), 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Yes | QDialogButtonBox.No)
        yes_button = buttons.button(QDialogButtonBox.Yes)
        no_button = buttons.button(QDialogButtonBox.No)
        yes_button.setText("Да")
        no_button.setText("Нет")
        yes_button.clicked.connect(dialog.accept)
        no_button.clicked.connect(dialog.reject)
        layout.addWidget(buttons)
        return bool(self._exec_popup(dialog))

    def _get_text(self, label: str, text: str = "") -> tuple[str, bool]:
        dialog = self._make_popup_dialog()
        layout = self._make_popup_layout(dialog)
        layout.addWidget(self._make_popup_label(label))
        line_edit = QLineEdit()
        line_edit.setText(text)
        line_edit.selectAll()
        layout.addWidget(line_edit)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("OK")
        buttons.button(QDialogButtonBox.Cancel).setText("Отмена")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        ok = bool(self._exec_popup(dialog))
        return line_edit.text(), ok

    def _get_item(self, label: str, choices: list[str]) -> tuple[str, bool]:
        dialog = self._make_popup_dialog()
        layout = self._make_popup_layout(dialog)
        layout.addWidget(self._make_popup_label(label))
        combo = QComboBox()
        for choice in choices:
            combo.addItem(self._t(choice), choice)
        combo.setEditable(False)
        layout.addWidget(combo)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("OK")
        buttons.button(QDialogButtonBox.Cancel).setText("Отмена")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        ok = bool(self._exec_popup(dialog))
        return str(combo.currentData()), ok

    def _make_popup_dialog(self) -> QDialog:
        dialog = QDialog(self)
        dialog.setWindowTitle(APP_NAME)
        dialog.setModal(True)
        dialog.setMinimumWidth(POPUP_MIN_WIDTH)
        dialog.setStyleSheet(self.styleSheet() + POPUP_MESSAGE_STYLE)
        return dialog

    @staticmethod
    def _make_popup_layout(dialog: QDialog) -> QVBoxLayout:
        root_layout = QVBoxLayout(dialog)
        root_layout.setContentsMargins(18, 18, 18, 18)
        root_layout.setSpacing(14)
        return root_layout

    def _exec_popup(self, dialog: QDialog) -> int:
        self._localize_widget_tree(dialog)
        MainWindow._fit_popup_to_content(dialog)
        return dialog.exec()

    @staticmethod
    def _fit_popup_to_content(dialog: QDialog) -> None:
        layout = dialog.layout()
        if layout is not None:
            layout.activate()
        dialog.adjustSize()
        hint = dialog.sizeHint()
        dialog.resize(max(POPUP_MIN_WIDTH, hint.width()), hint.height())

    @staticmethod
    def _make_popup_label(message: str) -> QLabel:
        label = QLabel(message)
        label.setTextFormat(Qt.PlainText)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        return label

    def _ui_state(self) -> str:
        if self._model_loading:
            if self._active_model_download_job_id is not None:
                return "model_downloading"
            return "model_loading"
        if self._summary_model_loading:
            return "summary_model_loading"
        if self._summary_running:
            return "summary_running"
        if self._live_stopping or self._close_after_live_drain:
            return "live_draining"
        if self._listening:
            return "listening"
        if self._importing_media and self._import_stop_requested:
            return "import_stopping"
        if self._importing_media and self._import_paused:
            return "import_paused"
        if self._importing_media:
            return "import_running"
        return "idle"

    def _is_busy(self) -> bool:
        return self._ui_state() != "idle" or bool(
            getattr(self, "_auth_in_progress", False)
        )

    @Slot()
    def _start_or_resume(self) -> None:
        if self._edit_session is not None and not self._resolve_pending_edit():
            return
        if self._ui_state() == "import_paused":
            self._resume_media_import()
            return
        self.start_listening()

    @Slot()
    def _pause_current_work(self) -> None:
        if self._ui_state() != "import_running":
            return
        self._import_paused = True
        self._media_import_pause_reason = None
        self._set_status("Импорт на паузе")
        self._refresh_transport_state()

    @Slot()
    def _stop_current_work(self) -> None:
        if self._model_loading:
            failed_live_mode = self._model_load_is_live
            had_local_fallback = self._pending_model_load_failure is not None
            if self._model_install_cancel_event is not None:
                self._model_install_cancel_event.set()
            if self._model_install_future is not None:
                self._model_install_future.cancel()
            if self._active_model_download_job_id is not None:
                self.model_download_service.cancel(
                    self._active_model_download_job_id
                )
            if self._model_preload_future is not None:
                self._model_preload_future.cancel()
            self._invalidate_model_load_callbacks()
            try:
                self._stop_worker_service(self.transcription, force=True)
            except Exception:
                logger.exception("failed to stop cancelled model preload")
            self._preloaded_model_keys.clear()
            self._finish_model_load_ui()
            self._recreate_transcription_after_model_load_failure(
                live_mode=failed_live_mode
            )
            self._reject_pending_model_load(
                "Подготовка локальной модели остановлена."
            )
            if not had_local_fallback:
                self._set_status(
                    "Загрузка модели остановлена; прогресс сохранён"
                )
            return
        if self._listening:
            self.stop_listening()
            return
        if self._live_stopping:
            return
        if self._summary_running:
            self._request_stop_summary()
            return
        if self._summary_model_loading:
            self._request_stop_summary_model_download()
            return
        if self._importing_media:
            self._request_stop_media_import()

    def _update_start_enabled(self) -> None:
        self._refresh_transport_state()

    def _refresh_transport_state(self) -> None:
        state = self._ui_state()
        has_dialog = self._active_dialog_id is not None
        idle = state == "idle"
        auth_idle = not self._auth_in_progress
        operation_idle = idle and auth_idle
        editing = self._edit_session is not None
        action_idle = operation_idle and not editing
        content_available = state in {
            "idle",
            "model_downloading",
            "summary_model_loading",
        }
        self.start_button.setEnabled(
            (action_idle and has_dialog) or state == "import_paused"
        )
        self.pause_button.setEnabled(state == "import_running")
        self.stop_button.setEnabled(
            state
            in {
                "listening",
                "import_running",
                "import_paused",
                "summary_running",
                "model_downloading",
                "summary_model_loading",
            }
        )
        self.recognize_button.setEnabled(operation_idle)
        self.new_dialog_button.setEnabled(operation_idle)
        self.dialog_list.setEnabled(
            not self._listening
            and not self._live_stopping
            and not self._importing_media
        )
        self.rename_dialog_button.setEnabled(operation_idle and has_dialog)
        self.delete_dialog_button.setEnabled(operation_idle and has_dialog)
        self._refresh_export_controls(content_available, has_dialog)
        self._refresh_summary_controls(operation_idle, has_dialog)
        self.model_combo.setEnabled(action_idle)
        self.settings_button.setEnabled(operation_idle)
        self.rename_speaker_button.setEnabled(action_idle)
        self.merge_speakers_button.setEnabled(action_idle)
        self.delete_speaker_button.setEnabled(action_idle)
        self.refresh_speakers_button.setEnabled(not self._model_loading)
        for bubble in self._chat_bubbles_by_utterance_id.values():
            bubble.edit_button.setEnabled(action_idle)
        if state == "import_paused":
            self.start_button.setToolTip(self._t("Продолжить распознавание файла"))
        elif idle:
            self.start_button.setToolTip(self._t("Начать live-запись"))
        elif state in {"model_loading", "model_downloading"}:
            self.start_button.setToolTip(self._t("Модель загружается"))
        elif state in {"summary_running", "summary_model_loading"}:
            self.start_button.setToolTip(self._t("AI / Саммери выполняется"))
            self.stop_button.setToolTip(self._t("Остановить подготовку саммери"))
        else:
            self.start_button.setToolTip(
                self._t("Start недоступен во время текущей операции")
            )
            self.stop_button.setToolTip("Stop")

    @Slot()
    def _open_settings_dialog(self) -> None:
        if self._edit_session is not None and not self._resolve_pending_edit():
            return
        if self._is_busy():
            self._show_info("Настройки можно менять только когда запись и импорт остановлены.")
            return

        dialog = QDialog(self)
        dialog.setWindowTitle("Настройки")
        dialog.setModal(True)
        dialog.setMinimumSize(700, 640)
        dialog.resize(760, 700)
        dialog.setStyleSheet(self.styleSheet())

        root_layout = QVBoxLayout(dialog)
        root_layout.setContentsMargins(18, 18, 18, 18)
        root_layout.setSpacing(14)

        settings_scroll = QScrollArea()
        settings_scroll.setObjectName("settingsScrollArea")
        settings_scroll.setWidgetResizable(True)
        settings_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        settings_content = QWidget()
        settings_content.setObjectName("settingsContent")
        layout = QVBoxLayout(settings_content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        settings_scroll.setWidget(settings_content)
        root_layout.addWidget(settings_scroll, 1)

        interface_title = QLabel("Интерфейс")
        interface_title.setObjectName("sectionTitle")
        layout.addWidget(interface_title)
        interface_form = QFormLayout()
        interface_form.setLabelAlignment(Qt.AlignLeft)
        interface_form.setFormAlignment(Qt.AlignTop)
        interface_form.setHorizontalSpacing(18)
        interface_form.setVerticalSpacing(12)
        interface_theme_combo = QComboBox()
        interface_theme_combo.setObjectName("interfaceThemeCombo")
        interface_theme_combo.addItem("Системный", THEME_SYSTEM)
        interface_theme_combo.addItem("Белый", THEME_WHITE)
        interface_theme_combo.addItem("Синий", THEME_BLUE)
        interface_theme_combo.addItem("Чёрный", THEME_BLACK)
        theme_index = interface_theme_combo.findData(self.ui_settings.theme_mode)
        interface_theme_combo.setCurrentIndex(max(0, theme_index))
        interface_language_combo = QComboBox()
        interface_language_combo.setObjectName("interfaceLanguageCombo")
        interface_language_combo.addItem("Системный", LANGUAGE_SYSTEM)
        interface_language_combo.addItem("Русский", LANGUAGE_RUSSIAN)
        interface_language_combo.addItem("English", LANGUAGE_ENGLISH)
        interface_language_combo.addItem("Deutsch", LANGUAGE_GERMAN)
        interface_language_combo.addItem("Français", LANGUAGE_FRENCH)
        interface_language_combo.addItem("Italiano", LANGUAGE_ITALIAN)
        interface_language_combo.addItem("Español", LANGUAGE_SPANISH)
        interface_language_combo.addItem("Português", LANGUAGE_PORTUGUESE)
        language_index = interface_language_combo.findData(
            self.ui_settings.language_mode
        )
        interface_language_combo.setCurrentIndex(max(0, language_index))
        interface_form.addRow("Цвет интерфейса", interface_theme_combo)
        interface_form.addRow("Язык интерфейса", interface_language_combo)
        layout.addLayout(interface_form)

        processing_title = QLabel("Обработка данных")
        processing_title.setObjectName("sectionTitle")
        layout.addWidget(processing_title)
        processing_form = QFormLayout()
        processing_form.setLabelAlignment(Qt.AlignLeft)
        processing_form.setFormAlignment(Qt.AlignTop)
        processing_form.setHorizontalSpacing(18)
        processing_form.setVerticalSpacing(12)
        processing_location_combo = QComboBox()
        processing_location_combo.setObjectName("processingLocationCombo")
        processing_location_combo.addItem("Локально", PROCESSING_LOCAL)
        processing_location_combo.addItem("В облаке", PROCESSING_CLOUD)
        processing_index = processing_location_combo.findData(
            self.processing_settings.location
        )
        processing_location_combo.setCurrentIndex(max(0, processing_index))
        processing_form.addRow("Место обработки", processing_location_combo)
        processing_hint = QLabel(
            "Облачный режим передаёт батчи аудио и полный текст "
            "саммери в Pretty Listener Cloud. Локальный режим "
            "работает без авторизации."
        )
        processing_hint.setObjectName("settingsHint")
        processing_hint.setWordWrap(True)
        processing_form.addRow("", processing_hint)
        layout.addLayout(processing_form)

        title = QLabel("Распознавание речи")
        title.setObjectName("sectionTitle")
        layout.addWidget(title)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignLeft)
        form.setFormAlignment(Qt.AlignTop)
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(12)

        model_combo = QComboBox()
        model_combo.setObjectName("transcriptionModelCombo")
        for model_spec in TRANSCRIPTION_MODEL_SPECS:
            model_combo.addItem(model_spec.label, model_spec.model_id)
        model_index = model_combo.findData(self.transcription_settings.model_size)
        model_combo.setCurrentIndex(max(0, model_index))

        live_model_combo = QComboBox()
        live_model_combo.setObjectName("liveTranscriptionModelCombo")
        for model_spec in TRANSCRIPTION_MODEL_SPECS:
            if model_spec.backend == TRANSCRIPTION_BACKEND_NEMO_SPEECH:
                continue
            live_model_combo.addItem(model_spec.label, model_spec.model_id)
        live_model_index = live_model_combo.findData(
            self.transcription_settings.live_model_size
        )
        if live_model_index < 0:
            live_model_index = live_model_combo.findData(DEFAULT_LIVE_MODEL_SIZE)
        live_model_combo.setCurrentIndex(max(0, live_model_index))

        device_combo = QComboBox()
        device_combo.setObjectName("sttDeviceCombo")
        device_choices = list_whisper_devices()
        choices_by_id = {choice.id: choice for choice in device_choices}
        for choice in device_choices:
            device_combo.addItem(choice.label, choice.id)
            row = device_combo.count() - 1
            device_combo.setItemData(row, choice.reason, Qt.ToolTipRole)
            if not choice.enabled:
                try:
                    item = device_combo.model().item(row)
                    item.setEnabled(False)
                except AttributeError:
                    pass
        current_device_id = self._settings_device_id(self.transcription_settings)
        current_index = device_combo.findData(current_device_id)
        if current_index < 0:
            current_index = device_combo.findData("auto")
        device_combo.setCurrentIndex(max(0, current_index))

        workers_spin = QSpinBox()
        workers_spin.setObjectName("sttWorkersSpin")
        workers_spin.setRange(1, cpu_worker_limit())
        initial_recommended = self._settings_recommended_workers(
            self.transcription_settings.model_size,
            self._runtime_for_model(self.transcription_settings.model_size),
        )
        workers_spin.setValue(
            self.transcription_settings.worker_limit or initial_recommended
        )

        diarization_combo = QComboBox()
        diarization_combo.setObjectName("diarizationBackendCombo")
        diarization_combo.addItem(
            "Community-1 (рекомендуется)",
            DIARIZATION_COMMUNITY,
        )
        diarization_combo.addItem(
            "ONNX алгоритм",
            DIARIZATION_LEGACY,
        )
        diarization_index = diarization_combo.findData(
            self.transcription_settings.diarization_backend
        )
        diarization_combo.setCurrentIndex(max(0, diarization_index))
        from .community_install import verify_community_install

        community_status = verify_community_install()
        diarization_status = QLabel(
            "Community-1 установлен"
            if community_status.get("ready")
            else "Community-1 не установлен: используйте команду установки"
        )
        diarization_status.setObjectName(
            "settingsHint" if community_status.get("ready") else "settingsWarning"
        )
        diarization_status.setWordWrap(True)

        runtime_value = QLabel("")
        runtime_value.setObjectName("settingsHint")
        recommendation_value = QLabel("")
        recommendation_value.setObjectName("settingsHint")
        memory_value = QLabel("")
        memory_value.setObjectName("settingsHint")
        warning_value = QLabel("")
        warning_value.setObjectName("settingsWarning")
        warning_value.setWordWrap(True)

        form.addRow("Модель файлов", model_combo)
        form.addRow("Модель live", live_model_combo)
        form.addRow("Железо STT", device_combo)
        form.addRow("Процессы STT", workers_spin)
        form.addRow("Диаризация файлов", diarization_combo)
        form.addRow("", diarization_status)
        form.addRow("Backend STT", runtime_value)
        form.addRow("Расчёт STT", recommendation_value)
        form.addRow("Память STT", memory_value)
        form.addRow("", warning_value)
        layout.addLayout(form)

        hint = QLabel(
            "Авто выбирает самый мощный доступный CUDA GPU, иначе CPU. "
            "AMD/Intel GPU показаны только диагностически и пока не используются."
        )
        hint.setObjectName("settingsHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        download_title = QLabel("Загрузка моделей")
        download_title.setObjectName("sectionTitle")
        layout.addWidget(download_title)
        download_form = QFormLayout()
        download_form.setLabelAlignment(Qt.AlignLeft)
        download_form.setFormAlignment(Qt.AlignTop)
        download_form.setHorizontalSpacing(18)
        download_form.setVerticalSpacing(12)
        download_route_combo = QComboBox()
        download_route_combo.setObjectName("hfRouteCombo")
        download_route_combo.addItem("Авто: проверить proxy и direct", "auto")
        download_route_combo.addItem("Системный proxy", "proxy")
        download_route_combo.addItem("Прямое подключение", "direct")
        route_index = download_route_combo.findData(
            self.model_download_settings.route_mode
        )
        download_route_combo.setCurrentIndex(max(0, route_index))
        download_profile_combo = QComboBox()
        download_profile_combo.setObjectName("hfDownloadProfileCombo")
        download_profile_combo.addItem("Максимум скорости", "maximum")
        download_profile_combo.addItem("Баланс", "balanced")
        download_profile_combo.addItem("Стабильный", "stable")
        profile_index = download_profile_combo.findData(
            self.model_download_settings.profile
        )
        download_profile_combo.setCurrentIndex(max(0, profile_index))
        download_form.addRow("Маршрут Hugging Face", download_route_combo)
        download_form.addRow("Профиль", download_profile_combo)
        layout.addLayout(download_form)
        download_hint = QLabel(
            "Авто сравнивает proxy и прямое подключение на коротком диапазоне. "
            "Загрузка идёт через Xet; при зависании приложение продолжает через "
            "параллельный HTTP Range и сохраняет partial между запусками."
        )
        download_hint.setObjectName("settingsHint")
        download_hint.setWordWrap(True)
        layout.addWidget(download_hint)

        summary_title = QLabel("AI / Саммери")
        summary_title.setObjectName("sectionTitle")
        layout.addWidget(summary_title)

        ollama_available = ollama_is_available()
        ollama_cli_available = ollama_command_available()
        summary_tabs = QTabWidget()
        summary_tabs.setObjectName("settingsInnerTabs")
        summary_models_tab = QWidget()
        summary_models_layout = QVBoxLayout(summary_models_tab)
        summary_models_layout.setContentsMargins(0, 8, 0, 0)
        summary_models_layout.setSpacing(12)
        summary_api_tab = QWidget()
        summary_api_layout = QVBoxLayout(summary_api_tab)
        summary_api_layout.setContentsMargins(0, 8, 0, 0)
        summary_api_layout.setSpacing(12)
        summary_tabs.addTab(summary_models_tab, "Модели")
        summary_tabs.addTab(summary_api_tab, "API")
        summary_tabs.setCurrentIndex(
            1
            if resolve_summary_backend(self.summary_settings.backend) == SUMMARY_BACKEND_API
            else 0
        )
        layout.addWidget(summary_tabs)

        summary_form = QFormLayout()
        summary_form.setLabelAlignment(Qt.AlignLeft)
        summary_form.setFormAlignment(Qt.AlignTop)
        summary_form.setHorizontalSpacing(18)
        summary_form.setVerticalSpacing(12)

        summary_model_combo = QComboBox()
        summary_model_combo.setObjectName("summaryModelCombo")
        summary_model_combo.addItem("Авто (подобрать при подготовке)    —", SUMMARY_MODEL_AUTO)
        for spec in summary_model_specs():
            summary_model_combo.addItem(spec.combo_label, spec.name)
            row = summary_model_combo.count() - 1
            summary_model_combo.setItemData(
                row,
                f"{spec.name} · примерно {self._format_size_mb(spec.estimated_memory_mb)}",
                Qt.ToolTipRole,
            )
        summary_model_index = summary_model_combo.findData(
            self.summary_settings.model_name
        )
        summary_model_combo.setCurrentIndex(max(0, summary_model_index))

        summary_context_spin = QSpinBox()
        summary_context_spin.setObjectName("summaryContextSpin")
        summary_context_spin.setRange(
            SUMMARY_MIN_CONTEXT_TOKENS,
            SUMMARY_MAX_CONTEXT_TOKENS,
        )
        summary_context_spin.setSingleStep(1024)
        summary_context_spin.setSuffix(" токенов")
        summary_context_spin.setKeyboardTracking(False)
        summary_context_spin.setValue(self.summary_settings.context_tokens)
        summary_context_spin.setToolTip(
            "Больший контекст вмещает больше текста, но увеличивает "
            "расход RAM/VRAM на KV-кэш и может замедлить генерацию."
        )

        summary_device_choices = self._summary_device_choices(device_choices)
        summary_choices_by_id = {
            choice.id: choice for choice in summary_device_choices
        }
        summary_device_combo = QComboBox()
        summary_device_combo.setObjectName("summaryDeviceCombo")
        for choice in summary_device_choices:
            summary_device_combo.addItem(choice.label, choice.id)
            row = summary_device_combo.count() - 1
            summary_device_combo.setItemData(row, choice.reason, Qt.ToolTipRole)
            if not choice.enabled:
                try:
                    item = summary_device_combo.model().item(row)
                    item.setEnabled(False)
                except AttributeError:
                    pass
        summary_device_index = summary_device_combo.findData(
            self._settings_device_id(self.summary_settings)
        )
        if summary_device_index < 0:
            summary_device_index = summary_device_combo.findData("auto")
        summary_device_combo.setCurrentIndex(max(0, summary_device_index))

        summary_gguf_path_edit = QLineEdit(self.summary_settings.local_gguf_path or "")
        summary_gguf_path_edit.setPlaceholderText("Не выбран")
        summary_gguf_path_edit.setMinimumWidth(0)
        summary_gguf_path_edit.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        summary_gguf_path_edit.setToolTip(
            "Путь к внешнему .gguf. Файл не копируется в каталог приложения."
        )
        choose_summary_gguf_button = QPushButton("Выбрать...")
        choose_summary_gguf_button.setToolTip("Выбрать скачанный вручную GGUF-файл")
        clear_summary_gguf_button = QPushButton("Сбросить")
        clear_summary_gguf_button.setToolTip("Не использовать внешний GGUF-файл")
        summary_gguf_widget = QWidget()
        summary_gguf_layout = QHBoxLayout(summary_gguf_widget)
        summary_gguf_layout.setContentsMargins(0, 0, 0, 0)
        summary_gguf_layout.setSpacing(8)
        summary_gguf_layout.addWidget(summary_gguf_path_edit, 1)
        summary_gguf_layout.addWidget(choose_summary_gguf_button)
        summary_gguf_layout.addWidget(clear_summary_gguf_button)

        summary_download_widget = QWidget()
        summary_download_layout = QHBoxLayout(summary_download_widget)
        summary_download_layout.setContentsMargins(0, 0, 0, 0)
        summary_download_layout.setSpacing(8)
        summary_ollama_download_button = QPushButton("Скачать через Ollama")
        summary_ollama_download_button.setToolTip(
            "Закрыть настройки и выполнить `ollama pull` для выбранной модели"
        )
        summary_open_model_button = QPushButton("Открыть GGUF")
        summary_open_model_button.setToolTip(
            "Открыть прямую ссылку GGUF, если она известна; иначе страницу модели"
        )
        summary_copy_model_url_button = QPushButton("Копировать URL")
        summary_copy_model_url_button.setToolTip(
            "Скопировать прямую ссылку GGUF, если она известна; иначе страницу модели"
        )
        if ollama_available:
            summary_download_layout.addWidget(summary_ollama_download_button)
        else:
            summary_ollama_download_button.setVisible(False)
        summary_download_layout.addWidget(summary_open_model_button)
        summary_download_layout.addWidget(summary_copy_model_url_button)
        summary_download_layout.addStretch(1)

        summary_backend_value = QLabel("")
        summary_backend_value.setObjectName("settingsHint")
        summary_memory_value = QLabel("")
        summary_memory_value.setObjectName("summaryMemoryValue")
        summary_memory_value.setWordWrap(True)
        summary_context_value = QLabel("")
        summary_context_value.setObjectName("summaryContextValue")
        summary_context_value.setWordWrap(True)
        summary_warning_value = QLabel("")
        summary_warning_value.setObjectName("summaryWarningValue")
        summary_warning_value.setWordWrap(True)

        summary_form.addRow("Модель AI", summary_model_combo)
        summary_form.addRow("Контекст модели", summary_context_spin)
        summary_form.addRow("Загрузка AI", summary_download_widget)
        summary_form.addRow("Железо AI", summary_device_combo)
        summary_form.addRow("Локальный GGUF", summary_gguf_widget)
        summary_form.addRow("Оценка", summary_backend_value)
        summary_form.addRow("Память", summary_memory_value)
        summary_form.addRow("Распределение", summary_context_value)
        summary_form.addRow("", summary_warning_value)
        summary_models_layout.addLayout(summary_form)

        summary_hint_text = (
            "Основной путь: встроенный GGUF или скачанный вручную `.gguf` в поле "
            "`Локальный GGUF`. Встроенная загрузка использует Xet и автоматически "
            "переходит на возобновляемый HTTP Range при сетевых проблемах."
        )
        if ollama_available:
            summary_hint_text += " Ollama обнаружен, поэтому доступна кнопка `Скачать через Ollama`."
        summary_hint = QLabel(summary_hint_text)
        summary_hint.setObjectName("settingsHint")
        summary_hint.setWordWrap(True)
        summary_models_layout.addWidget(summary_hint)

        api_profiles = {
            provider: profile.normalized()
            for provider, profile in (
                self.summary_settings.api_profiles or {}
            ).items()
        }
        for provider_spec in summary_api_provider_specs():
            api_profiles.setdefault(
                provider_spec.provider_id,
                SummaryApiProfile(provider=provider_spec.provider_id).normalized(),
            )
        active_api_provider = {"id": self.summary_settings.api_provider}
        api_form = QFormLayout()
        api_form.setLabelAlignment(Qt.AlignLeft)
        api_form.setFormAlignment(Qt.AlignTop)
        api_form.setHorizontalSpacing(18)
        api_form.setVerticalSpacing(12)
        api_provider_combo = QComboBox()
        for provider_spec in summary_api_provider_specs():
            api_provider_combo.addItem(provider_spec.label, provider_spec.provider_id)
        api_provider_index = api_provider_combo.findData(self.summary_settings.api_provider)
        api_provider_combo.setCurrentIndex(max(0, api_provider_index))
        api_model_edit = QLineEdit()
        api_base_url_edit = QLineEdit()
        api_key_edit = QLineEdit()
        api_key_edit.setEchoMode(QLineEdit.Password)
        api_key_edit.setPlaceholderText("sk-...")
        api_context_spin = QSpinBox()
        api_context_spin.setRange(8_000, 240_000)
        api_context_spin.setSingleStep(4_000)
        api_test_button = QPushButton("Проверить API")
        api_privacy_hint = QLabel(
            "API backend отправляет текст выбранного диалога внешнему провайдеру. "
            "Ключ хранится локально в settings.json."
        )
        api_privacy_hint.setObjectName("settingsHint")
        api_privacy_hint.setWordWrap(True)
        api_warning_value = QLabel("")
        api_warning_value.setObjectName("settingsWarning")
        api_warning_value.setWordWrap(True)
        api_form.addRow("Provider", api_provider_combo)
        api_form.addRow("Model", api_model_edit)
        api_form.addRow("Base URL", api_base_url_edit)
        api_form.addRow("API key", api_key_edit)
        api_form.addRow("Context budget", api_context_spin)
        api_form.addRow("", api_test_button)
        api_form.addRow("", api_warning_value)
        summary_api_layout.addLayout(api_form)
        summary_api_layout.addWidget(api_privacy_hint)

        buttons = QDialogButtonBox(QDialogButtonBox.Apply | QDialogButtonBox.Cancel)
        apply_button = buttons.button(QDialogButtonBox.Apply)
        apply_button.setText("Применить")
        buttons.button(QDialogButtonBox.Cancel).setText("Отмена")
        root_layout.addWidget(buttons)

        def selected_device_choice():
            choice_id = device_combo.currentData()
            return choices_by_id.get(str(choice_id))

        def selected_summary_device_choice():
            choice_id = summary_device_combo.currentData()
            return summary_choices_by_id.get(str(choice_id))

        def selected_model() -> str:
            return str(model_combo.currentData() or DEFAULT_MODEL_SIZE)

        def selected_live_model() -> str:
            return str(live_model_combo.currentData() or DEFAULT_LIVE_MODEL_SIZE)

        def selected_summary_spec_for_actions():
            choice = selected_summary_device_choice()
            device_mode = choice.device_mode if choice is not None else DEVICE_AUTO
            device_index = choice.device_index if choice is not None else None
            model_name = str(summary_model_combo.currentData())
            if summary_model_is_selected(model_name):
                return summary_model_by_name(model_name), False
            return recommend_summary_model(device_mode, device_index).spec, True

        def selected_runtime(model_size: str | None = None) -> WhisperRuntime:
            model = model_size or selected_model()
            if (
                transcription_model_spec(model).backend
                == TRANSCRIPTION_BACKEND_NEMO_SPEECH
            ):
                return parakeet_runtime_descriptor()
            choice = selected_device_choice()
            if choice is None or choice.device_mode == "auto":
                return resolve_whisper_runtime(model, DEVICE_AUTO)
            if choice.device_mode == "cpu":
                return resolve_whisper_runtime(model, DEVICE_CPU)
            if choice.device_mode == "cuda":
                return resolve_whisper_runtime(
                    model,
                    DEVICE_CUDA,
                    choice.device_index,
                )
            return WhisperRuntime(reason="Unsupported device selected")

        def refresh_preview(reset_workers: bool = False) -> None:
            model = selected_model()
            runtime = selected_runtime(model)
            live_runtime = selected_runtime(selected_live_model())
            is_parakeet = (
                transcription_model_spec(model).backend
                == TRANSCRIPTION_BACKEND_NEMO_SPEECH
            )
            if is_parakeet:
                device_combo.setToolTip(
                    "Parakeet для файлов работает на CPU. "
                    "Выбранная CUDA GPU применяется к live Whisper."
                )
            else:
                device_combo.setToolTip("")
            recommended = self._settings_recommended_workers(model, runtime)
            workers_were_blocked = workers_spin.blockSignals(True)
            workers_spin.setMaximum(1 if is_parakeet else cpu_worker_limit())
            if reset_workers or is_parakeet:
                workers_spin.setValue(recommended)
            workers_spin.blockSignals(workers_were_blocked)
            chosen = workers_spin.value()
            effective = self._transcription_worker_count(model, runtime, chosen)
            if is_parakeet:
                runtime_value.setText(
                    f"Файлы: {runtime.label} · Live: {live_runtime.label}"
                )
                runtime_value.setToolTip(
                    f"Файлы: {runtime.reason}\nLive: {live_runtime.reason}"
                )
            else:
                runtime_value.setText(runtime.label)
                runtime_value.setToolTip(runtime.reason)
            recommendation_value.setText(
                f"рекомендуется {recommended} · целевой максимум {effective} · adaptive 1→{effective}"
            )
            memory_value.setText(
                f"примерно {self._format_size_mb(transcription_model_memory_mb(model) * chosen)} RAM "
                f"при {chosen} процессах"
            )
            if is_parakeet:
                warning_value.setText(
                    "Parakeet использует один CPU-процесс для файлов. "
                    "Live Whisper использует выбранную CUDA GPU."
                )
            elif chosen > recommended:
                warning_value.setText(
                    "Вы выбрали больше процессов, чем рекомендует RAM guard. "
                    "Импорт начнёт с 1 worker и будет повышать лимит постепенно. "
                    "При OOM приложение откатится к последнему стабильному лимиту."
                )
            else:
                warning_value.setText("")
            self._localize_widget_tree(dialog)

        def format_summary_memory(estimate) -> str:  # type: ignore[no-untyped-def]
            breakdown = (
                f"модель {self._format_size_mb(estimate.model_memory_mb)} + "
                f"KV-кэш {self._format_size_mb(estimate.kv_cache_memory_mb)} + "
                f"runtime {self._format_size_mb(estimate.runtime_memory_mb)} = "
                f"пик {self._format_size_mb(estimate.peak_memory_mb)}"
            )
            capacity = (
                f"запас {self._format_size_mb(estimate.safety_reserve_mb)} · "
                f"безопасно нужно "
                f"{self._format_size_mb(estimate.required_available_mb)} свободно"
            )
            available: list[str] = []
            if estimate.available_memory_mb is not None:
                available.append(
                    f"RAM {self._format_size_mb(estimate.available_memory_mb)}"
                )
            if estimate.selected_vram_mb is not None:
                available.append(
                    f"VRAM {self._format_size_mb(estimate.selected_vram_mb)}"
                )
            if available:
                capacity += f" · сейчас {' / '.join(available)}"
            return f"{breakdown}\n{capacity}"

        def refresh_summary_preview() -> None:
            context_policy = summary_context_policy(summary_context_spin.value())
            if summary_tabs.currentIndex() == 1:
                profile = api_profile_from_controls()
                provider = summary_api_provider_by_id(profile.provider)
                summary_backend_value.setText(
                    f"API · {provider.label} · {profile.model}"
                )
                summary_memory_value.setText(
                    f"context budget: {profile.context_budget_chars} символов"
                )
                summary_context_value.setText(
                    f"локальный профиль: {context_policy.context_tokens} токенов · "
                    f"вход ≤ {context_policy.max_prompt_tokens('extract')} · "
                    f"ответ ≤ {context_policy.extract.max_output_tokens} · "
                    f"запас {context_policy.safety_tokens}"
                )
                if not profile.api_key:
                    summary_warning_value.setText("Для API-саммери нужен API key.")
                else:
                    summary_warning_value.setText("")
                self._localize_widget_tree(dialog)
                return
            choice = selected_summary_device_choice()
            device_mode = choice.device_mode if choice is not None else DEVICE_AUTO
            device_index = choice.device_index if choice is not None else None
            effective_backend = SUMMARY_BACKEND_BUILTIN_GGUF
            model_name = str(summary_model_combo.currentData())
            recommendation = None
            if summary_model_is_selected(model_name):
                spec = summary_model_by_name(model_name)
            else:
                recommendation = recommend_summary_model(device_mode, device_index)
                spec = recommendation.spec
            estimate = estimate_summary_hardware(
                spec.name,
                device_mode,
                device_index,
                stt_runtime_label=selected_runtime().label,
                context_tokens=context_policy.context_tokens,
                model_path=summary_gguf_path_edit.text().strip() or None,
            )
            backend_label = self._summary_backend_label(effective_backend)
            if recommendation is None:
                summary_backend_value.setText(f"{backend_label} · {estimate.label}")
            else:
                summary_backend_value.setText(
                    f"{backend_label} · {estimate.label} · будет выбрана {spec.label}"
                )
            summary_memory_value.setText(format_summary_memory(estimate))
            summary_context_value.setText(
                f"{context_policy.context_tokens} токенов · "
                f"вход ≤ {context_policy.max_prompt_tokens('extract')} · "
                f"ответ ≤ {context_policy.extract.max_output_tokens} · "
                f"запас {context_policy.safety_tokens}"
            )
            if recommendation is not None:
                summary_warning_value.setText(
                    f"Авто-подбор: {recommendation.reason}."
                    + (f"\n{estimate.warning}" if estimate.warning else "")
                )
            else:
                summary_warning_value.setText(estimate.warning or "")
            local_path = summary_gguf_path_edit.text().strip()
            if local_path:
                extra = ""
                if Path(local_path).suffix.lower() != ".gguf":
                    extra = "Локальный файл должен иметь расширение .gguf."
                elif effective_backend == SUMMARY_BACKEND_OLLAMA:
                    extra = "Локальный GGUF используется только со встроенным backend, не с Ollama."
                else:
                    extra = "Будет использован внешний GGUF без копирования в приложение."
                current_warning = summary_warning_value.text().strip()
                summary_warning_value.setText(
                    f"{current_warning}\n{extra}".strip()
                )
            self._localize_widget_tree(dialog)

        def choose_summary_gguf() -> None:
            selected_path, _ = QFileDialog.getOpenFileName(
                dialog,
                self._t("Выбрать GGUF-модель"),
                summary_gguf_path_edit.text().strip() or "",
                "GGUF models (*.gguf *.GGUF)",
            )
            if selected_path:
                summary_gguf_path_edit.setText(selected_path)
                refresh_summary_preview()

        def clear_summary_gguf() -> None:
            summary_gguf_path_edit.clear()
            refresh_summary_preview()

        def save_current_api_profile() -> None:
            provider = summary_api_provider_by_id(active_api_provider["id"]).provider_id
            api_profiles[provider] = SummaryApiProfile(
                provider=provider,
                base_url=api_base_url_edit.text(),
                model=api_model_edit.text(),
                api_key=api_key_edit.text(),
                context_budget_chars=api_context_spin.value(),
            ).normalized()

        def load_api_profile(provider_id: str) -> None:
            provider = summary_api_provider_by_id(provider_id).provider_id
            profile = api_profiles[provider].normalized()
            active_api_provider["id"] = provider
            api_model_edit.setText(profile.model)
            api_base_url_edit.setText(profile.base_url)
            api_key_edit.setText(profile.api_key)
            api_context_spin.setValue(profile.context_budget_chars)
            api_test_button.setEnabled(bool(profile.api_key.strip()))
            api_warning_value.setText("")

        def api_profile_from_controls() -> SummaryApiProfile:
            provider = summary_api_provider_by_id(active_api_provider["id"]).provider_id
            return SummaryApiProfile(
                provider=provider,
                base_url=api_base_url_edit.text(),
                model=api_model_edit.text(),
                api_key=api_key_edit.text(),
                context_budget_chars=api_context_spin.value(),
            ).normalized()

        def open_summary_model_url() -> None:
            spec, _ = selected_summary_spec_for_actions()
            QDesktopServices.openUrl(QUrl(summary_model_manual_download_url(spec.name)))

        def copy_summary_model_url() -> None:
            spec, _ = selected_summary_spec_for_actions()
            url = summary_model_manual_download_url(spec.name)
            QApplication.clipboard().setText(url)
            summary_warning_value.setText(self._t(f"Ссылка скопирована:\n{url}"))

        def on_api_provider_changed() -> None:
            save_current_api_profile()
            provider = str(api_provider_combo.currentData())
            load_api_profile(provider)
            refresh_summary_preview()

        def refresh_api_test_button() -> None:
            api_test_button.setEnabled(bool(api_key_edit.text().strip()))
            refresh_summary_preview()

        def test_summary_api() -> None:
            save_current_api_profile()
            profile = api_profile_from_controls()
            if not profile.api_key:
                api_warning_value.setText(self._t("Укажите API key."))
                return
            try:
                result = OpenAICompatibleSummaryService(profile, timeout=20).test_connection()
            except Exception as exc:
                api_warning_value.setText(self._t(f"API ошибка: {exc}"))
                return
            api_warning_value.setText(self._t(f"API отвечает: {result[:120]}"))

        def download_summary_with_ollama() -> None:
            if self._is_busy():
                self._show_info("Остановите текущую операцию перед загрузкой AI-модели.")
                return
            if not ollama_available:
                self._show_warning("Ollama не найден на компьютере.")
                return
            summary_choice = selected_summary_device_choice()
            if summary_choice is None or not summary_choice.enabled:
                self._show_warning("Выбранное AI-устройство не поддерживается.")
                return
            spec, was_auto = selected_summary_spec_for_actions()
            tag = summary_model_ollama_tag(spec.name)
            download_method = (
                f"Будет запущена команда:\nollama pull {tag}"
                if ollama_cli_available
                else f"Будет выполнена загрузка через Ollama REST API:\n{tag}"
            )
            auto_text = (
                "Модель AI не выбрана, поэтому будет использована рекомендация.\n\n"
                if was_auto
                else ""
            )
            if not self._confirm(
                f"{auto_text}"
                f"{download_method}\n\n"
                "После загрузки backend саммери будет переключён на Ollama. "
                "Для генерации саммери сервис Ollama должен отвечать."
            ):
                return
            summary_settings = replace(
                self.summary_settings,
                backend=SUMMARY_BACKEND_OLLAMA,
                model_name=spec.name,
                device_mode=summary_choice.device_mode,
                device_index=summary_choice.device_index,
                local_gguf_path=None,
                context_tokens=summary_context_spin.value(),
            ).normalized()
            self._apply_summary_settings(summary_settings)
            dialog.accept()
            QTimer.singleShot(
                0,
                lambda model=spec.name: self._begin_summary_model_pull(
                    model,
                    force_ollama_cli=ollama_cli_available,
                ),
            )

        model_combo.currentTextChanged.connect(lambda *_: refresh_preview(True))
        live_model_combo.currentTextChanged.connect(lambda *_: refresh_preview(True))
        device_combo.currentIndexChanged.connect(lambda *_: refresh_preview(True))
        workers_spin.valueChanged.connect(lambda *_: refresh_preview(False))
        model_combo.currentTextChanged.connect(lambda *_: refresh_summary_preview())
        device_combo.currentIndexChanged.connect(lambda *_: refresh_summary_preview())
        summary_model_combo.currentIndexChanged.connect(
            lambda *_: refresh_summary_preview()
        )
        summary_context_spin.valueChanged.connect(
            lambda *_: refresh_summary_preview()
        )
        summary_tabs.currentChanged.connect(lambda *_: refresh_summary_preview())
        summary_device_combo.currentIndexChanged.connect(
            lambda *_: refresh_summary_preview()
        )
        summary_gguf_path_edit.textChanged.connect(lambda *_: refresh_summary_preview())
        api_provider_combo.currentIndexChanged.connect(lambda *_: on_api_provider_changed())
        api_model_edit.textChanged.connect(lambda *_: refresh_summary_preview())
        api_base_url_edit.textChanged.connect(lambda *_: refresh_summary_preview())
        api_key_edit.textChanged.connect(lambda *_: refresh_api_test_button())
        api_context_spin.valueChanged.connect(lambda *_: refresh_summary_preview())
        api_test_button.clicked.connect(test_summary_api)
        choose_summary_gguf_button.clicked.connect(choose_summary_gguf)
        clear_summary_gguf_button.clicked.connect(clear_summary_gguf)
        summary_open_model_button.clicked.connect(open_summary_model_url)
        summary_copy_model_url_button.clicked.connect(copy_summary_model_url)
        summary_ollama_download_button.clicked.connect(download_summary_with_ollama)
        load_api_profile(active_api_provider["id"])
        refresh_preview(False)
        refresh_summary_preview()

        def apply_settings() -> None:
            if self._is_busy():
                self._show_info("Остановите текущую операцию перед применением настроек.")
                return
            selected_processing_location = str(
                processing_location_combo.currentData()
            )
            cloud_login_requested = (
                selected_processing_location == PROCESSING_CLOUD
                and not self._cloud_is_authenticated()
            )
            if cloud_login_requested:
                # Preserve every other setting applied in this dialog. Cloud
                # remains a pending intent until browser authentication succeeds.
                selected_processing_location = PROCESSING_LOCAL
            choice = selected_device_choice()
            if choice is None or not choice.enabled:
                self._show_warning("Выбранное устройство не поддерживается.")
                return
            summary_choice = selected_summary_device_choice()
            if summary_choice is None or not summary_choice.enabled:
                self._show_warning("Выбранное AI-устройство не поддерживается.")
                return
            runtime = selected_runtime()
            model = selected_model()
            recommended = self._settings_recommended_workers(model, runtime)
            if workers_spin.value() > recommended and not self._confirm(
                "Выбранное количество процессов выше безопасной рекомендации.\n"
                "Это может привести к нехватке памяти при тяжёлых моделях.\n"
                "Применить настройки?"
            ):
                return
            save_current_api_profile()
            summary_backend = (
                SUMMARY_BACKEND_API
                if summary_tabs.currentIndex() == 1
                else SUMMARY_BACKEND_BUILTIN_GGUF
            )
            selected_summary_model_name = str(summary_model_combo.currentData())
            if summary_backend != SUMMARY_BACKEND_API and summary_model_is_selected(
                selected_summary_model_name
            ):
                summary_spec = summary_model_by_name(selected_summary_model_name)
                summary_estimate = estimate_summary_hardware(
                    summary_spec.name,
                    summary_choice.device_mode,
                    summary_choice.device_index,
                    stt_runtime_label=runtime.label,
                    context_tokens=summary_context_spin.value(),
                    model_path=summary_gguf_path_edit.text().strip() or None,
                )
                if summary_estimate.warning and not self._confirm(
                    "Выбранная AI-модель может быть тяжёлой для текущего железа.\n\n"
                    f"{summary_estimate.warning}\n\n"
                    "Применить настройки?"
                ):
                    return
            else:
                summary_spec = None
            summary_local_gguf_path = summary_gguf_path_edit.text().strip() or None
            if summary_backend != SUMMARY_BACKEND_API and summary_local_gguf_path:
                gguf_path = Path(summary_local_gguf_path).expanduser()
                if gguf_path.suffix.lower() != ".gguf":
                    self._show_warning("Выбранный AI-файл должен иметь расширение .gguf.")
                    return
                if not gguf_path.is_file():
                    self._show_warning(
                        "Выбранный локальный GGUF-файл не найден.\n"
                        "Выберите существующий файл или сбросьте поле."
                    )
                    return
            settings = TranscriptionSettings(
                model_size=model,
                live_model_size=selected_live_model(),
                device_mode=choice.device_mode,
                device_index=choice.device_index,
                worker_limit=workers_spin.value(),
                diarization_backend=str(diarization_combo.currentData()),
            ).normalized()
            download_settings = ModelDownloadSettings(
                route_mode=str(download_route_combo.currentData()),
                profile=str(download_profile_combo.currentData()),
            ).normalized()
            summary_settings = SummarySettings(
                backend=summary_backend,
                model_name=(
                    summary_spec.name
                    if summary_spec is not None
                    else SUMMARY_MODEL_AUTO
                ),
                device_mode=summary_choice.device_mode,
                device_index=summary_choice.device_index,
                local_gguf_path=summary_local_gguf_path,
                api_provider=summary_api_provider_by_id(
                    active_api_provider["id"]
                ).provider_id,
                api_profiles=api_profiles,
                context_tokens=summary_context_spin.value(),
            ).normalized()
            ui_settings = replace(
                self.ui_settings,
                theme_mode=str(interface_theme_combo.currentData()),
                language_mode=str(interface_language_combo.currentData()),
            ).normalized()
            language_changed = (
                ui_settings.language_mode != self.ui_settings.language_mode
            )
            old_key = self._model_key(
                self.transcription_settings.model_size,
                self._runtime_for_model(self.transcription_settings.model_size),
            )
            old_summary_model = self.summary_settings.model_name
            self.model_download_settings = download_settings
            save_model_download_settings(download_settings)
            self._set_processing_location(selected_processing_location)
            self.ui_settings = ui_settings
            save_ui_settings(ui_settings)
            self._apply_theme()
            self._apply_transcription_settings(settings)
            self._apply_summary_settings(summary_settings)
            runtime = self._runtime_for_model(settings.model_size)
            new_key = self._model_key(settings.model_size, runtime)
            preload_now = (
                not cloud_login_requested
                and
                new_key != old_key
                and new_key not in self._preloaded_model_keys
                and self._confirm_model_load(
                    settings.model_size,
                    runtime,
                    "предварительной подготовки модели",
                )
            )
            preload_summary_now = (
                not cloud_login_requested
                and
                summary_backend != SUMMARY_BACKEND_API
                and
                summary_spec is not None
                and
                summary_settings.model_name != old_summary_model
                and not summary_settings.local_gguf_path
                and self._confirm_summary_model_load(summary_settings.model_name)
            )
            dialog.accept()
            if cloud_login_requested:
                self._pending_cloud_switch = True
                QTimer.singleShot(
                    0,
                    lambda: self._start_cloud_login(prompt_switch=True),
                )
            if preload_now:
                if preload_summary_now:
                    self._pending_summary_model_pull = summary_settings.model_name
                QTimer.singleShot(
                    0,
                    lambda model=settings.model_size, runtime=runtime, key=new_key: (
                        self._begin_model_load(model, runtime, key)
                    ),
                )
            elif preload_summary_now:
                QTimer.singleShot(
                    0,
                    lambda model=summary_settings.model_name: self._begin_summary_model_pull(
                        model
                    ),
                )
            if language_changed:
                QTimer.singleShot(
                    0,
                    lambda: self._show_info(
                        "Язык интерфейса изменится после перезапуска Pretty Listener."
                    ),
                )

        buttons.rejected.connect(dialog.reject)
        apply_button.clicked.connect(apply_settings)
        # QComboBox derives its minimum size from the longest item by default.
        # Device/runtime labels can be wider than the settings viewport, and
        # the intentionally disabled horizontal scrollbar then clips the
        # right-hand drop-down arrow.  Keep item text available in the popup
        # and tooltips, but let every field shrink with the viewport.
        for settings_combo in settings_content.findChildren(QComboBox):
            settings_combo.setMinimumWidth(0)
            settings_combo.setMinimumContentsLength(12)
            settings_combo.setSizeAdjustPolicy(
                QComboBox.AdjustToMinimumContentsLengthWithIcon
            )
            settings_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._localize_widget_tree(dialog)
        dialog.exec()

    def _load_export_settings_to_controls(self) -> None:
        settings = self.chat_export_settings.normalized()
        selected_formats = set(settings.export_formats or (settings.export_format,))
        for export_format, checkbox in self.export_format_checkboxes.items():
            checkbox.blockSignals(True)
            checkbox.setChecked(export_format in selected_formats)
            checkbox.blockSignals(False)
        time_index = self.export_time_combo.findData(settings.time_format)
        self.export_time_combo.blockSignals(True)
        self.export_time_combo.setCurrentIndex(max(0, time_index))
        self.export_time_combo.blockSignals(False)
        speaker_index = self.export_speaker_combo.findData(settings.speaker_mode)
        self.export_speaker_combo.blockSignals(True)
        self.export_speaker_combo.setCurrentIndex(max(0, speaker_index))
        self.export_speaker_combo.blockSignals(False)

    def _load_summary_export_settings_to_controls(self) -> None:
        settings = self.summary_export_settings.normalized()
        selected_formats = set(settings.export_formats or (settings.export_format,))
        for export_format, checkbox in self.summary_export_format_checkboxes.items():
            checkbox.blockSignals(True)
            checkbox.setChecked(export_format in selected_formats)
            checkbox.blockSignals(False)

    def _selected_export_formats(self) -> tuple[str, ...]:
        return tuple(
            export_format
            for export_format, _ in self._export_format_choices()
            if self.export_format_checkboxes[export_format].isChecked()
        )

    def _export_settings_from_controls(self) -> ChatExportSettings | None:
        formats = self._selected_export_formats()
        if not formats:
            return None
        return ChatExportSettings(
            export_format=formats[0],
            export_formats=formats,
            time_format=str(self.export_time_combo.currentData()),
            speaker_mode=str(self.export_speaker_combo.currentData()),
        ).normalized()

    def _export_settings_changed(self) -> None:
        settings = self._export_settings_from_controls()
        if settings is not None:
            self.chat_export_settings = settings
            save_chat_export_settings(settings)
        self._refresh_transport_state()

    def _selected_summary_export_formats(self) -> tuple[str, ...]:
        return tuple(
            export_format
            for export_format, _ in self._export_format_choices()
            if self.summary_export_format_checkboxes[export_format].isChecked()
        )

    def _summary_export_settings_from_controls(
        self,
    ) -> SummaryExportSettings | None:
        formats = self._selected_summary_export_formats()
        if not formats:
            return None
        return SummaryExportSettings(
            export_format=formats[0],
            export_formats=formats,
        ).normalized()

    def _summary_export_settings_changed(self) -> None:
        settings = self._summary_export_settings_from_controls()
        if settings is not None:
            self.summary_export_settings = settings
            save_summary_export_settings(settings)
        self._refresh_transport_state()

    def _selected_summary(self):
        if self._active_dialog_id is None:
            return None
        summary_id = self.summary_version_combo.currentData()
        if summary_id is None:
            return None
        return next(
            (
                summary
                for summary in self.repository.list_dialog_summaries(
                    self._active_dialog_id
                )
                if summary.id == int(summary_id)
            ),
            None,
        )

    def _refresh_export_controls(self, idle: bool, has_dialog: bool) -> None:
        active_dialog = self._active_dialog_summary()
        if active_dialog is None:
            self.export_dialog_label.setText(
                self._t("Выберите диалог для экспорта")
            )
        else:
            self.export_dialog_label.setText(
                self._t(f"Диалог: {active_dialog.title}")
            )
        has_formats = bool(self._selected_export_formats())
        self.export_save_button.setEnabled(idle and has_dialog and has_formats)
        self.export_time_combo.setEnabled(idle)
        self.export_speaker_combo.setEnabled(idle)
        for checkbox in self.export_format_checkboxes.values():
            checkbox.setEnabled(idle)
        selected_summary = self._selected_summary() if has_dialog else None
        if selected_summary is None:
            self.summary_export_dialog_label.setText(
                self._t("Выберите сохранённую версию саммери")
            )
        else:
            active_dialog = self._active_dialog_summary()
            dialog_title = "" if active_dialog is None else active_dialog.title
            self.summary_export_dialog_label.setText(
                self._t(
                    f"Саммери: {dialog_title} · версия #{selected_summary.id}"
                )
            )
        has_summary_formats = bool(self._selected_summary_export_formats())
        self.summary_export_save_button.setEnabled(
            idle and selected_summary is not None and has_summary_formats
        )
        for checkbox in self.summary_export_format_checkboxes.values():
            checkbox.setEnabled(idle)

    def _refresh_summary_controls(self, idle: bool, has_dialog: bool) -> None:
        if not hasattr(self, "prepare_summary_button"):
            return
        editing = self._edit_session is not None
        self.prepare_summary_button.setEnabled(idle and has_dialog and not editing)
        self.summary_version_combo.setEnabled(has_dialog and not self._summary_running)
        selected_summary = self._selected_summary() if has_dialog else None
        summary_editing = (
            self._edit_session is not None
            and self._edit_session.kind == "summary"
        )
        self.summary_edit_button.setEnabled(
            idle and selected_summary is not None and not summary_editing
        )
        self.summary_save_button.setEnabled(idle and summary_editing)
        self.summary_cancel_edit_button.setEnabled(idle and summary_editing)

    def _current_edit_text(self) -> str:
        session = self._edit_session
        if session is None:
            return ""
        if session.kind == "summary":
            return self.summary_text.toPlainText()
        bubble = self._chat_bubbles_by_utterance_id.get(session.entity_id)
        return session.original_text if bubble is None else bubble.text_edit.toPlainText()

    def _edit_is_dirty(self) -> bool:
        session = self._edit_session
        return session is not None and self._current_edit_text() != session.original_text

    def _set_summary_editing_style(self, editing: bool) -> None:
        self.summary_text.setProperty("editing", editing)
        self.summary_text.style().unpolish(self.summary_text)
        self.summary_text.style().polish(self.summary_text)

    def _begin_summary_edit(self) -> None:
        if self._ui_state() != "idle":
            return
        selected = self._selected_summary()
        if selected is None:
            self._show_info("Выберите сохранённую версию саммери.")
            return
        if self._edit_session is not None:
            if (
                self._edit_session.kind == "summary"
                and self._edit_session.entity_id == selected.id
            ):
                return
            if not self._resolve_pending_edit():
                return
        self._edit_session = EditSession(
            kind="summary",
            entity_id=selected.id,
            dialog_id=selected.dialog_id,
            revision=selected.revision,
            original_text=selected.summary_text,
        )
        self.summary_text.setPlainText(selected.summary_text)
        self.summary_text.setReadOnly(False)
        self._set_summary_editing_style(True)
        self.summary_edit_button.hide()
        self.summary_save_button.show()
        self.summary_cancel_edit_button.show()
        self.summary_text.setFocus()
        self._refresh_transport_state()

    def _save_summary_edit(self) -> bool:
        session = self._edit_session
        if session is None or session.kind != "summary":
            return False
        try:
            saved = self.repository.update_dialog_summary_text(
                session.entity_id,
                self.summary_text.toPlainText(),
                expected_revision=session.revision,
            )
        except RevisionConflictError:
            self._show_warning(
                "Эта версия саммери уже была изменена. "
                "Скопируйте свои правки, выйдите из редактора и откройте версию заново."
            )
            return False
        except Exception as exc:
            self._show_warning(f"Не удалось сохранить саммери:\n{exc}")
            return False
        session.revision = saved.revision
        session.original_text = saved.summary_text
        self.summary_text.blockSignals(True)
        self.summary_text.setPlainText(saved.summary_text)
        self.summary_text.blockSignals(False)
        self._set_status("Саммери сохранено")
        self._refresh_transport_state()
        return True

    def _cancel_summary_edit(self) -> None:
        if self._edit_session is None or self._edit_session.kind != "summary":
            return
        self._resolve_pending_edit()

    def _begin_utterance_edit(self, utterance_id: int) -> None:
        if self._ui_state() != "idle":
            return
        utterance = next(
            (item for item in self.chat.utterances if item.id == utterance_id),
            None,
        )
        bubble = self._chat_bubbles_by_utterance_id.get(utterance_id)
        if utterance is None or bubble is None or utterance.dialog_id is None:
            return
        if self._edit_session is not None:
            if (
                self._edit_session.kind == "utterance"
                and self._edit_session.entity_id == utterance_id
            ):
                return
            if not self._resolve_pending_edit():
                return
        self._edit_session = EditSession(
            kind="utterance",
            entity_id=utterance.id,
            dialog_id=utterance.dialog_id,
            revision=utterance.revision,
            original_text=utterance.text,
        )
        bubble.begin_edit()
        self._refresh_transport_state()

    def _save_utterance_edit(self) -> bool:
        session = self._edit_session
        if session is None or session.kind != "utterance":
            return False
        bubble = self._chat_bubbles_by_utterance_id.get(session.entity_id)
        if bubble is None:
            return False
        try:
            saved = self.repository.update_utterance_text(
                session.entity_id,
                bubble.text_edit.toPlainText(),
                expected_revision=session.revision,
            )
        except RevisionConflictError:
            self._show_warning(
                "Эта реплика уже была изменена. "
                "Скопируйте свои правки и откройте диалог заново."
            )
            return False
        except Exception as exc:
            self._show_warning(f"Не удалось сохранить реплику:\n{exc}")
            return False
        session.revision = saved.revision
        session.original_text = saved.text
        bubble.apply_utterance(saved)
        self.chat.utterances = [
            saved if item.id == saved.id else item for item in self.chat.utterances
        ]
        self._rebuild_chat_search(reset_index=True)
        self._load_dialogs(select_dialog_id=self._active_dialog_id, load_chat=False)
        self._set_status("Реплика сохранена")
        self._refresh_transport_state()
        return True

    def _cancel_utterance_edit(self) -> None:
        if self._edit_session is None or self._edit_session.kind != "utterance":
            return
        self._resolve_pending_edit()

    def _save_active_edit(self) -> bool:
        session = self._edit_session
        if session is None:
            return False
        if session.kind == "summary":
            return self._save_summary_edit()
        return self._save_utterance_edit()

    def _ask_pending_edit_action(self) -> str:
        dialog = self._make_popup_dialog()
        layout = self._make_popup_layout(dialog)
        layout.addWidget(
            self._make_popup_label(
                "Есть несохранённые изменения. При переходе они будут потеряны.\n\n"
                "Сохраните их кнопкой с дискетой или сочетанием Ctrl+S."
            ),
            1,
        )
        buttons = QDialogButtonBox()
        save_button = buttons.addButton("Сохранить", QDialogButtonBox.AcceptRole)
        discard_button = buttons.addButton(
            "Не сохранять",
            QDialogButtonBox.DestructiveRole,
        )
        cancel_button = buttons.addButton("Отмена", QDialogButtonBox.RejectRole)
        choice = {"value": "cancel"}

        def choose(value: str) -> None:
            choice["value"] = value
            dialog.accept()

        save_button.clicked.connect(lambda: choose("save"))
        discard_button.clicked.connect(lambda: choose("discard"))
        cancel_button.clicked.connect(dialog.reject)
        layout.addWidget(buttons)
        self._exec_popup(dialog)
        return choice["value"]

    def _leave_active_edit(self, *, restore_original: bool) -> None:
        session = self._edit_session
        if session is None:
            return
        if session.kind == "summary":
            visible_text = session.original_text
            try:
                fresh = next(
                    (
                        item
                        for item in self.repository.list_dialog_summaries(
                            session.dialog_id
                        )
                        if item.id == session.entity_id
                    ),
                    None,
                )
            except Exception:
                logger.exception(
                    "failed to refresh summary after edit summary_id=%s",
                    session.entity_id,
                )
                fresh = None
            if fresh is not None:
                visible_text = fresh.summary_text
            if self.summary_version_combo.currentData() == session.entity_id:
                self.summary_text.setPlainText(visible_text)
            self.summary_text.setReadOnly(True)
            self._set_summary_editing_style(False)
            self.summary_save_button.hide()
            self.summary_cancel_edit_button.hide()
            self.summary_edit_button.show()
        else:
            bubble = self._chat_bubbles_by_utterance_id.get(session.entity_id)
            if bubble is not None:
                try:
                    fresh_utterance = next(
                        (
                            item
                            for item in self.repository.list_utterances(
                                session.dialog_id
                            )
                            if item.id == session.entity_id
                        ),
                        None,
                    )
                except Exception:
                    logger.exception(
                        "failed to refresh utterance after edit utterance_id=%s",
                        session.entity_id,
                    )
                    fresh_utterance = None
                if fresh_utterance is not None:
                    bubble.apply_utterance(fresh_utterance)
                    self.chat.utterances = [
                        fresh_utterance if item.id == fresh_utterance.id else item
                        for item in self.chat.utterances
                    ]
                    self._rebuild_chat_search(reset_index=True)
                elif restore_original:
                    bubble.text_edit.setPlainText(session.original_text)
                bubble.end_edit()
        self._edit_session = None
        self._refresh_transport_state()

    def _resolve_pending_edit(self) -> bool:
        if self._edit_session is None:
            return True
        if not self._edit_is_dirty():
            self._leave_active_edit(restore_original=False)
            return True
        action = self._ask_pending_edit_action()
        if action == "cancel":
            return False
        if action == "save":
            if not self._save_active_edit():
                return False
            self._leave_active_edit(restore_original=False)
            return True
        self._leave_active_edit(restore_original=True)
        return True

    def _request_tab_switch(self, index: int) -> None:
        if index == self.tabs.currentIndex():
            return
        if not self._resolve_pending_edit():
            return
        self.tabs.setCurrentIndex(index)

    @Slot(int)
    def _on_tab_changed(self, index: int) -> None:
        if self._navigation_guard_active:
            return
        previous = self._previous_tab_index
        if index != previous and self._edit_session is not None:
            if not self._resolve_pending_edit():
                self._navigation_guard_active = True
                try:
                    self.tabs.setCurrentIndex(previous)
                finally:
                    self._navigation_guard_active = False
                self._refresh_tab_switch_buttons()
                return
        self._previous_tab_index = index
        self._refresh_tab_switch_buttons()

    def _load_summary_versions(self, select_summary_id: int | None = None) -> None:
        if not hasattr(self, "summary_version_combo"):
            return
        if self._edit_session is not None and self._edit_session.kind == "summary":
            return
        self.summary_version_combo.blockSignals(True)
        self.summary_version_combo.clear()
        if self._active_dialog_id is None:
            self.summary_text.clear()
            self.summary_version_combo.addItem(
                self._t("Нет выбранного диалога"),
                None,
            )
            self.summary_version_combo.blockSignals(False)
            self._refresh_transport_state()
            return
        summaries = self.repository.list_dialog_summaries(self._active_dialog_id)
        if not summaries:
            self.summary_text.clear()
            self.summary_version_combo.addItem(
                self._t("Саммери ещё не подготовлено"),
                None,
            )
            self.summary_version_combo.blockSignals(False)
            self._refresh_transport_state()
            return
        selected_index = 0
        for index, summary in enumerate(summaries):
            label = (
                f"{datetime.fromtimestamp(summary.completed_at).strftime('%d.%m %H:%M')} "
                f"· {summary.model_label} · {summary.source_utterance_count} фраз"
            )
            self.summary_version_combo.addItem(self._t(label), summary.id)
            if summary.id == select_summary_id:
                selected_index = index
        self.summary_version_combo.setCurrentIndex(selected_index)
        self._summary_previous_index = selected_index
        self.summary_version_combo.blockSignals(False)
        self._show_selected_summary_version()
        self._refresh_transport_state()

    @Slot()
    def _summary_version_changed(self) -> None:
        selected_index = self.summary_version_combo.currentIndex()
        if self._navigation_guard_active:
            return
        if self._edit_session is not None:
            selected_id = self.summary_version_combo.currentData()
            same_summary = (
                self._edit_session.kind == "summary"
                and self._edit_session.entity_id == selected_id
            )
            if not same_summary and not self._resolve_pending_edit():
                self._navigation_guard_active = True
                try:
                    self.summary_version_combo.blockSignals(True)
                    self.summary_version_combo.setCurrentIndex(
                        self._summary_previous_index
                    )
                    self.summary_version_combo.blockSignals(False)
                finally:
                    self._navigation_guard_active = False
                return
        self._summary_previous_index = selected_index
        self._show_selected_summary_version()
        self._refresh_transport_state()

    def _show_selected_summary_version(self) -> None:
        if self._edit_session is not None and self._edit_session.kind == "summary":
            return
        if self._active_dialog_id is None:
            self.summary_text.clear()
            return
        summary_id = self.summary_version_combo.currentData()
        for summary in self.repository.list_dialog_summaries(self._active_dialog_id):
            if summary.id == summary_id:
                self.summary_text.setPlainText(summary.summary_text)
                return
        latest = self.repository.get_latest_dialog_summary(self._active_dialog_id)
        self.summary_text.setPlainText("" if latest is None else latest.summary_text)

    @Slot()
    def _prepare_dialog_summary(self) -> None:
        if getattr(self, "_edit_session", None) is not None and not self._resolve_pending_edit():
            return
        if self._is_busy():
            self._show_info("Остановите текущую операцию перед подготовкой саммери.")
            return
        dialog = self._active_dialog_summary()
        if dialog is None:
            self._show_info("Выберите диалог для саммери.")
            return
        utterances = self.repository.list_utterances(dialog.id)
        if not utterances:
            self._show_info("В выбранном диалоге пока нет фраз.")
            return
        if MainWindow._cloud_processing_active(self):
            self._prepare_cloud_summary(dialog, utterances)
            return
        spec = self._summary_model_for_prepare()
        if spec is None:
            return
        worker_reusable = self._summary_worker_is_reusable(spec)
        if (
            self._effective_summary_backend() != SUMMARY_BACKEND_API
            and not worker_reusable
        ):
            estimate = estimate_summary_hardware(
                spec.name,
                self.summary_settings.device_mode,
                self.summary_settings.device_index,
                stt_runtime_label=self._whisper_runtime.label,
                context_tokens=self.summary_settings.context_tokens,
                model_path=self.summary_settings.local_gguf_path,
            )
            if getattr(estimate, "blocked", False):
                self._show_warning(
                    "Локальную AI-модель нельзя безопасно запустить.\n\n"
                    f"{estimate.warning or 'Недостаточно свободной RAM/VRAM.'}\n\n"
                    "Уменьшите контекст, выберите меньшую модель или освободите память."
                )
                return
            if estimate.warning and not self._confirm(
                "Выбранная AI-модель может быть тяжёлой для текущего железа.\n\n"
                f"{estimate.warning}\n\n"
                "Запустить подготовку саммери?"
            ):
                return
        hf_fallback_hint = (
            "При желании модель можно скачать самостоятельно и выбрать в поле `Локальный GGUF`."
        )
        if ollama_is_available():
            hf_fallback_hint = (
                "Также можно скачать модель самостоятельно и выбрать её в поле "
                "`Локальный GGUF`, либо нажать `Скачать через Ollama` в настройках."
            )
        if self._summary_hf_download_needed(spec.name) and not self._confirm(
            "Для встроенного GGUF backend модель нужно скачать через Hugging Face.\n\n"
            "Загрузка использует быстрый Xet и при зависании продолжится через "
            "возобновляемый HTTP Range. Остановка сохранит уже скачанные блоки.\n\n"
            f"{hf_fallback_hint}\n\n"
            "Продолжить загрузку через Hugging Face?"
        ):
            return
        self._summary_running = True
        self._summary_started_at = time.monotonic()
        self._summary_created_at = time.time()
        self._summary_source_count = len(utterances)
        job_id = uuid.uuid4().hex
        self._summary_job_id = job_id
        self._summary_future = None
        self.summary_progress.setRange(0, 100)
        self.summary_progress.setValue(0)
        self.summary_progress.setFormat(self._t("Саммери: подготовка"))
        self.summary_text.setPlainText(self._t("Готовлю саммери..."))
        self._set_status(f"Саммери: {spec.label}")
        self._refresh_transport_state()
        options = self._summary_generation_options()
        summary_service = self.summary_service
        summary_service.begin_job()

        def run_summary() -> str:
            def emit_progress(progress: SummaryProgress) -> None:
                self.signals.summary_progress.emit((job_id, progress))

            return summary_service.prepare_summary(
                utterances,
                spec.name,
                progress=emit_progress,
                options=options,
            )

        future = self._summary_executor.submit(run_summary)
        self._summary_future = future
        future.add_done_callback(
            lambda done, job_id=job_id, dialog_id=dialog.id, model=spec: self._on_summary_future_done(
                done,
                job_id,
                dialog_id,
                model.name,
                model.label,
                len(utterances),
                self._summary_created_at or time.time(),
            )
        )

    def _prepare_cloud_summary(self, dialog: object, utterances: list[Utterance]) -> None:
        service = self.cloud_processing
        if service is None:
            self._show_warning("Облачная обработка недоступна.")
            return
        dialog_id = int(getattr(dialog, "id"))
        dialog_title = str(getattr(dialog, "title"))
        job_id = uuid.uuid4().hex
        created_at = time.time()
        self._summary_running = True
        self._summary_started_at = time.monotonic()
        self._summary_created_at = created_at
        self._summary_source_count = len(utterances)
        self._summary_job_id = job_id
        self.summary_progress.setRange(0, 0)
        self.summary_progress.setFormat(self._t("Саммери: облачная обработка"))
        self.summary_text.setPlainText(self._t("Готовлю саммери в облаке…"))
        self._set_status("Саммери: облачная обработка")
        self._refresh_transport_state()
        future = self._cloud_executor.submit(
            service.summarize,
            dialog_id,
            dialog_title,
            utterances,
            prompt_version=SUMMARY_PROMPT_VERSION,
        )
        self._summary_future = future  # type: ignore[assignment]

        def completed(done: concurrent.futures.Future[object]) -> None:
            try:
                summary = done.result()
            except Exception as exc:
                try:
                    self.signals.summary_failed.emit((job_id, exc, True))
                except RuntimeError:
                    pass
                return
            payload = (
                job_id,
                dialog_id,
                str(getattr(summary, "model", "cloud")),
                str(getattr(summary, "model_label", "Pretty Listener Cloud")),
                str(getattr(summary, "text", "")),
                int(getattr(summary, "source_utterance_count", len(utterances))),
                created_at,
                float(getattr(summary, "completed_at", None) or time.time()),
            )
            try:
                self.signals.summary_ready.emit(payload)
            except RuntimeError:
                pass

        future.add_done_callback(completed)

    def _summary_model_for_prepare(self):
        if self._effective_summary_backend() == SUMMARY_BACKEND_API:
            profile = self.summary_settings.active_api_profile()
            if not profile.api_key:
                provider = summary_api_provider_by_id(profile.provider)
                self._show_warning(f"Укажите API key для {provider.label} в настройках.")
                return None
            return summary_api_model_spec(profile)
        if summary_model_is_selected(self.summary_settings.model_name):
            return summary_model_by_name(self.summary_settings.model_name)
        recommendation = recommend_summary_model(
            self.summary_settings.device_mode,
            self.summary_settings.device_index,
        )
        spec = recommendation.spec
        backend_label = self._summary_backend_label(self._effective_summary_backend())
        source_hint = (
            f"Будет использован выбранный локальный GGUF:\n{self.summary_settings.local_gguf_path}"
            if self.summary_settings.local_gguf_path
            else (
                "Для подготовки саммери нужно скачать эту модель через выбранный backend, "
                "если её ещё нет локально."
            )
        )
        if not self._confirm(
            "Модель для саммери не выбрана.\n\n"
            f"По текущему железу приложение рекомендует: {spec.label} ({spec.parameters}).\n"
            f"Железо: {recommendation.hardware_label}.\n"
            f"Backend: {backend_label}.\n"
            f"Причина: {recommendation.reason}.\n\n"
            f"{source_hint}\n\n"
            "Начать подготовку саммери?"
        ):
            return None
        self.summary_settings = replace(
            self.summary_settings,
            model_name=spec.name,
        ).normalized()
        save_summary_settings(self.summary_settings)
        self._refresh_settings_summary()
        return spec

    def _summary_generation_options(self) -> dict[str, object]:
        context_policy = summary_context_policy(self.summary_settings.context_tokens)
        options: dict[str, object] = {
            "temperature": 0.1,
            "top_p": 0.8,
            "repeat_penalty": 1.18,
            "top_k": 40,
            "stop": ["<|im_end|>", "<|endoftext|>"],
            "max_tokens": context_policy.extract.max_output_tokens,
            "context_tokens": context_policy.context_tokens,
        }
        if self._effective_summary_backend() == SUMMARY_BACKEND_OLLAMA:
            options.update(ollama_options_for_device(self.summary_settings.device_mode))
        return options

    def _on_summary_future_done(
        self,
        future: concurrent.futures.Future[str],
        job_id: str,
        dialog_id: int,
        model_name: str,
        model_label: str,
        source_count: int,
        created_at: float,
    ) -> None:
        try:
            summary_text = future.result()
        except Exception as exc:
            logger.exception("dialog summary failed dialog_id=%s", dialog_id)
            self.signals.summary_failed.emit((job_id, str(exc)))
            return
        self.signals.summary_ready.emit(
            (
                job_id,
                dialog_id,
                model_name,
                model_label,
                summary_text,
                source_count,
                created_at,
                time.time(),
            )
        )

    @Slot(object)
    def _on_summary_progress(self, payload: object) -> None:
        if self._closing:
            return
        if (
            isinstance(payload, tuple)
            and len(payload) == 2
            and isinstance(payload[1], SummaryProgress)
        ):
            job_id, progress = payload
            if job_id != self._summary_job_id:
                return
        elif isinstance(payload, SummaryProgress):
            progress = payload
        else:
            return
        if not (self._summary_running or self._summary_model_loading):
            return
        if progress.percent is None:
            if self._summary_running:
                self.summary_progress.setRange(0, 100)
            else:
                self.summary_progress.setRange(0, 0)
            self.summary_progress.setFormat(
                self._t(f"Саммери: {progress.stage}")
            )
        else:
            self.summary_progress.setRange(0, 100)
            self.summary_progress.setValue(progress.progress_percent)
            self.summary_progress.setFormat(
                self._t(f"Саммери: {progress.stage} · {progress.progress_percent}%")
            )
        detail = f" · {progress.detail}" if progress.detail else ""
        self._set_status(f"Саммери: {progress.stage}{detail}")

    @Slot(object)
    def _on_summary_ready(self, payload) -> None:  # type: ignore[no-untyped-def]
        if self._closing:
            return
        (
            job_id,
            dialog_id,
            model_name,
            model_label,
            summary_text,
            source_count,
            created_at,
            completed_at,
        ) = payload
        if job_id in self._stopped_summary_job_ids or job_id != self._summary_job_id:
            return
        try:
            summary = self.repository.insert_dialog_summary(
                dialog_id=dialog_id,
                model_name=model_name,
                model_label=model_label,
                prompt_version=SUMMARY_PROMPT_VERSION,
                summary_text=summary_text,
                source_utterance_count=source_count,
                created_at=created_at,
                completed_at=completed_at,
            )
        except Exception as exc:
            logger.exception("failed to save dialog summary dialog_id=%s", dialog_id)
            self._finish_summary_ui()
            self._show_warning(f"Не удалось сохранить саммери:\n{exc}")
            return
        self._finish_summary_ui(done=True)
        self._set_status("Саммери готово")
        if self._cloud_is_authenticated():
            self._load_cloud_profile(force=True)
        if dialog_id == self._active_dialog_id:
            self._load_summary_versions(select_summary_id=summary.id)
            self._request_tab_switch(3)

    @Slot(object)
    def _on_summary_failed(self, payload: object) -> None:
        if self._closing:
            return
        cloud_error: object | None = None
        if isinstance(payload, tuple) and len(payload) == 3:
            job_id, cloud_error, _cloud_marker = payload
            if job_id in self._stopped_summary_job_ids or job_id != self._summary_job_id:
                return
            message = str(getattr(cloud_error, "message", None) or cloud_error)
        elif isinstance(payload, tuple) and len(payload) == 2:
            job_id, raw_message = payload
            if job_id in self._stopped_summary_job_ids or job_id != self._summary_job_id:
                return
            message = str(raw_message)
        else:
            message = str(payload)
        self._finish_summary_ui()
        self._show_selected_summary_version()
        self._set_status("Ошибка саммери")
        if cloud_error is not None:
            if self._offer_local_processing(
                cloud_error,
                action="подготовку саммери",
            ):
                QTimer.singleShot(0, self._prepare_dialog_summary)
            return
        if self.summary_settings.backend == SUMMARY_BACKEND_OLLAMA and "Ollama не отвечает" in message:
            self._apply_summary_settings(
                replace(self.summary_settings, backend=SUMMARY_BACKEND_BUILTIN_GGUF)
            )
            self._show_warning(
                "Ollama не отвечает. Приложение переключилось на встроенный GGUF backend.\n"
                "Повторите подготовку саммери."
            )
            return
        self._show_warning(f"Не удалось подготовить саммери:\n{message}")

    def _request_stop_summary(self) -> None:
        if not self._summary_running:
            return
        job_id = self._summary_job_id
        if job_id:
            self._stopped_summary_job_ids.add(job_id)
            if len(self._stopped_summary_job_ids) > 50:
                self._stopped_summary_job_ids = set(
                    list(self._stopped_summary_job_ids)[-25:]
                )
        future = self._summary_future
        if future is not None:
            future.cancel()
        self._set_status("Останавливаю саммери...")
        try:
            close = getattr(self.summary_service.backend, "close", None)
            if callable(close):
                close()
        except Exception:
            logger.exception("failed to stop summary backend")
        try:
            self._summary_executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            logger.exception("failed to shutdown summary executor")
        self._summary_executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        self.summary_service = DialogSummaryService(self._new_summary_backend())
        self._finish_summary_ui()
        self.summary_text.setPlainText(self._t("Саммери остановлено."))
        self._set_status("Саммери остановлено")

    def _finish_summary_ui(self, done: bool = False) -> None:
        self._summary_running = False
        self._summary_model_loading = False
        self._summary_started_at = None
        self._summary_created_at = None
        self._summary_source_count = 0
        self._summary_job_id = None
        self._summary_future = None
        self._summary_model_future = None
        self._summary_model_job_id = None
        self._summary_model_job_service = None
        self.summary_progress.setRange(0, 100)
        self.summary_progress.setValue(100 if done else 0)
        self.summary_progress.setFormat(
            self._t("Саммери: готово" if done else "Саммери: idle")
        )
        self._refresh_transport_state()

    @Slot()
    def _export_active_dialog(self) -> None:
        if self._edit_session is not None and not self._resolve_pending_edit():
            return
        if self._ui_state() not in {
            "idle",
            "model_downloading",
            "summary_model_loading",
        }:
            self._show_info("Остановите текущую операцию перед экспортом диалога.")
            return
        settings = self._export_settings_from_controls()
        if settings is None:
            self._show_info("Выберите хотя бы один формат для экспорта.")
            return
        self.chat_export_settings = settings
        save_chat_export_settings(settings)
        dialog = self._active_dialog_summary()
        if dialog is None:
            self._show_info("Выберите диалог для экспорта.")
            return
        selected_dir = QFileDialog.getExistingDirectory(
            self,
            self._t("Куда сохранить чат"),
            "",
        )
        if not selected_dir:
            return
        try:
            utterances = self.repository.list_utterances(dialog.id)
            exported_at = datetime.now()
            paths = []
            for export_format in settings.export_formats or (settings.export_format,):
                format_settings = replace(
                    settings,
                    export_format=export_format,
                    export_formats=(export_format,),
                )
                paths.append(
                    self.chat_exporter.export_dialog(
                        dialog,
                        utterances,
                        format_settings,
                        Path(selected_dir),
                        exported_at=exported_at,
                    )
                )
        except Exception as exc:
            logger.exception("chat export failed dialog_id=%s", dialog.id)
            self._show_warning(f"Не удалось экспортировать диалог:\n{exc}")
            return
        names = "\n".join(path.name for path in paths[:8])
        extra = "" if len(paths) <= 8 else f"\n...и ещё {len(paths) - 8}"
        self._set_status(f"Диалог сохранён: {len(paths)} файл(ов)")
        self._show_info(f"Диалог сохранён.\nФайлы:\n{names}{extra}")

    @Slot()
    def _export_active_summary(self) -> None:
        if self._edit_session is not None and not self._resolve_pending_edit():
            return
        if self._ui_state() not in {
            "idle",
            "model_downloading",
            "summary_model_loading",
        }:
            self._show_info("Остановите текущую операцию перед экспортом саммери.")
            return
        settings = self._summary_export_settings_from_controls()
        if settings is None:
            self._show_info("Выберите хотя бы один формат для экспорта саммери.")
            return
        dialog = self._active_dialog_summary()
        summary = self._selected_summary()
        if dialog is None or summary is None:
            self._show_info("Выберите сохранённую версию саммери.")
            return
        self.summary_export_settings = settings
        save_summary_export_settings(settings)
        selected_dir = QFileDialog.getExistingDirectory(
            self,
            self._t("Куда сохранить саммери"),
            "",
        )
        if not selected_dir:
            return
        try:
            exported_at = datetime.now()
            paths = []
            for export_format in settings.export_formats or (settings.export_format,):
                format_settings = replace(
                    settings,
                    export_format=export_format,
                    export_formats=(export_format,),
                )
                paths.append(
                    self.summary_exporter.export_summary(
                        dialog,
                        summary,
                        format_settings,
                        Path(selected_dir),
                        exported_at=exported_at,
                    )
                )
        except Exception as exc:
            logger.exception(
                "summary export failed dialog_id=%s summary_id=%s",
                dialog.id,
                summary.id,
            )
            self._show_warning(f"Не удалось экспортировать саммери:\n{exc}")
            return
        names = "\n".join(path.name for path in paths[:8])
        extra = "" if len(paths) <= 8 else f"\n...и ещё {len(paths) - 8}"
        self._set_status(f"Саммери сохранено: {len(paths)} файл(ов)")
        self._show_info(f"Саммери сохранено.\nФайлы:\n{names}{extra}")

    def _active_dialog_summary(self):
        if self._active_dialog_id is None:
            return None
        for dialog in self.repository.list_dialogs():
            if dialog.id == self._active_dialog_id:
                return dialog
        return None

    @staticmethod
    def _export_format_choices() -> list[tuple[str, str]]:
        return [
            ("txt", "TXT (.txt)"),
            ("md", "Markdown (.md)"),
            ("html", "HTML (.html)"),
            ("csv", "CSV (.csv)"),
            ("pdf", "PDF (.pdf)"),
            ("docx", "DOCX (.docx)"),
        ]

    @staticmethod
    def _export_time_choices() -> list[tuple[str, str]]:
        return [
            ("iso", "YYYY-MM-DD HH:MM:SS"),
            ("ru", "DD.MM.YYYY HH:MM"),
            ("unix", "Unix"),
            ("none", "Не добавлять"),
        ]

    @staticmethod
    def _export_speaker_choices() -> list[tuple[str, str]]:
        return [
            ("name", "Имя"),
            ("source", "Источник"),
            ("name_source", "Имя + источник"),
            ("none", "Не добавлять"),
        ]

    @staticmethod
    def _export_format_label(export_format: str) -> str:
        labels = dict(MainWindow._export_format_choices())
        return labels.get(export_format, export_format)

    @staticmethod
    def _summary_backend_choices() -> list[tuple[str, str]]:
        choices = [
            (SUMMARY_BACKEND_BUILTIN_GGUF, "Встроенный GGUF / внешний файл"),
            (SUMMARY_BACKEND_API, "API"),
            (SUMMARY_BACKEND_AUTO, "Авто (встроенный GGUF)"),
        ]
        if ollama_is_available():
            choices.append((SUMMARY_BACKEND_OLLAMA, "Ollama"))
        return choices

    @staticmethod
    def _summary_backend_label(backend: str) -> str:
        labels = dict(MainWindow._summary_backend_choices())
        return labels.get(backend, backend)

    def _settings_device_id(self, settings: TranscriptionSettings) -> str:
        if settings.device_mode == DEVICE_CPU:
            return "cpu"
        if settings.device_mode == DEVICE_CUDA and settings.device_index is not None:
            return f"cuda:{settings.device_index}"
        if settings.device_mode == DEVICE_METAL:
            return "metal"
        return "auto"

    def _settings_device_label(self, settings: TranscriptionSettings) -> str:
        if settings.device_mode == DEVICE_CPU:
            return "CPU"
        if settings.device_mode == DEVICE_CUDA:
            index = 0 if settings.device_index is None else settings.device_index
            return f"CUDA {index}"
        if settings.device_mode == DEVICE_METAL:
            return "Apple Metal"
        return "Авто"

    @staticmethod
    def _summary_device_choices(device_choices):
        capabilities = build_capabilities()
        if capabilities.builtin_summary_accelerator == "metal":
            choice_type = type(device_choices[0])
            return [
                choice_type(
                    id="auto",
                    label="Авто · Apple Metal",
                    device_mode="auto",
                    reason="Использовать Metal backend встроенной GGUF-модели",
                ),
                choice_type(
                    id="cpu",
                    label="CPU",
                    device_mode="cpu",
                    reason="Не использовать Metal GPU",
                ),
                choice_type(
                    id="metal",
                    label="Apple Metal",
                    device_mode="metal",
                    reason="Встроенный llama.cpp с Metal offload",
                ),
            ]
        if capabilities.builtin_summary_accelerator == "cuda":
            # The NVIDIA release flavor carries a CUDA-enabled llama.cpp.
            # Use an independent logical NVIDIA inventory: a broken/missing
            # CTranslate2 STT runtime must not hide a working llama.cpp GPU.
            cuda_choices = [
                replace(choice, reason=f"llama.cpp CUDA offload; {choice.reason}")
                for choice in list_nvidia_devices()
            ]
            return [
                choice
                for choice in device_choices
                if choice.device_mode in {"auto", "cpu"}
            ] + cuda_choices
        return [
            choice
            for choice in device_choices
            if choice.device_mode in {"auto", "cpu"}
        ]

    def _settings_recommended_workers(
        self,
        model_size: str,
        runtime: WhisperRuntime,
    ) -> int:
        return self._transcription_worker_count(model_size, runtime, None)

    @staticmethod
    def _transcription_worker_count(
        model_size: str,
        runtime: WhisperRuntime,
        user_limit: int | None,
    ) -> int:
        try:
            return transcription_worker_count(model_size, runtime, user_limit)
        except TypeError:
            return transcription_worker_count(model_size, runtime)

    def _effective_worker_count(
        self,
        model_size: str | None = None,
        runtime: WhisperRuntime | None = None,
    ) -> int:
        model = model_size or self.model_combo.currentText()
        selected_runtime = runtime or self._runtime_for_model(model)
        return self._transcription_worker_count(
            model,
            selected_runtime,
            self.transcription_settings.worker_limit,
        )

    def _apply_transcription_settings(self, settings: TranscriptionSettings) -> None:
        if self._is_busy():
            self._show_info("Настройки можно применять только когда приложение idle.")
            return
        settings = settings.normalized()
        active_model = getattr(
            self.transcription,
            "model_size",
            self.transcription_settings.live_model_size,
        )
        old_key = self._model_key(
            active_model,
            self._runtime_for_model(active_model),
        )
        self.transcription_settings = settings
        # Device mode/index is shared by all Whisper models, while Parakeet has
        # its own CPU-only backend.  Invalidate every cached descriptor so a
        # newly selected CUDA GPU is applied to both file and live Whisper.
        self._whisper_runtime_by_model.clear()
        if settings.live_model_size != self._whisper_model_path_model:
            self._whisper_model_path = None
            self._whisper_model_path_model = None
        save_transcription_settings(settings)
        self.model_combo.blockSignals(True)
        self.model_combo.setCurrentText(settings.model_size)
        self.model_combo.blockSignals(False)
        self._refresh_whisper_runtime(settings.live_model_size)
        self._refresh_media_import_worker_limit(settings.model_size)
        new_key = self._model_key(settings.live_model_size, self._whisper_runtime)
        if new_key != old_key:
            self._preloaded_model_keys.clear()
        self._stop_worker_service(self.transcription, force=True)
        self._stop_worker_service(self.media_import, force=True)
        self.transcription = self._new_transcription_service(
            settings.live_model_size,
            live_mode=True,
        )
        self.media_import = self._new_media_import_service(settings.model_size)
        self._refresh_settings_summary()
        self._refresh_transport_state()
        if new_key != old_key:
            self._set_status(
                f"Выбраны модели: файлы {settings.model_size}, "
                f"live {settings.live_model_size}; "
                "скачивание начнётся при Start/Распознать"
            )
            self.processing_progress.setRange(0, 100)
            self.processing_progress.setValue(0)
            self.processing_progress.setFormat(
                self._t(
                    f"Live-модель {settings.live_model_size}: "
                    "ещё не загружалась"
                )
            )
        else:
            self._set_status("Настройки применены")

    def _apply_summary_settings(self, settings: SummarySettings) -> None:
        if self._is_busy():
            self._show_info("Настройки можно применять только когда приложение idle.")
            return
        normalized = settings.normalized()
        if (
            resolve_summary_backend(normalized.backend) == SUMMARY_BACKEND_OLLAMA
            and not ollama_service_available()
        ):
            normalized = replace(
                normalized,
                backend=SUMMARY_BACKEND_BUILTIN_GGUF,
            ).normalized()
        self.summary_settings = normalized
        save_summary_settings(self.summary_settings)
        try:
            close = getattr(self.summary_service.backend, "close", None)
            if callable(close):
                close()
        except Exception:
            logger.exception("failed to close previous summary backend")
        self.summary_service = DialogSummaryService(self._new_summary_backend())
        self._refresh_settings_summary()

    def _refresh_settings_summary(self) -> None:
        if not hasattr(self, "settings_summary_label"):
            return
        model = self.transcription_settings.model_size
        model_label = transcription_model_spec(model).label
        live_model_label = transcription_model_spec(
            self.transcription_settings.live_model_size
        ).label
        runtime = self._runtime_for_model(model)
        workers = self._effective_worker_count(model, runtime)
        effective_summary_backend = self._effective_summary_backend()
        if effective_summary_backend == SUMMARY_BACKEND_API:
            summary_label = self.summary_settings.active_api_profile().display_label
        elif summary_model_is_selected(self.summary_settings.model_name):
            summary_label = summary_model_by_name(self.summary_settings.model_name).label
        else:
            recommendation = recommend_summary_model(
                self.summary_settings.device_mode,
                self.summary_settings.device_index,
            )
            summary_label = self._t(f"Авто → {recommendation.spec.label}")
        backend_label = self._t(self._summary_backend_label(effective_summary_backend))
        device_label = self._t(
            self._settings_device_label(self.transcription_settings)
        )
        local_gguf_label = (
            self._t(" · внешний GGUF")
            if self.summary_settings.local_gguf_path
            else ""
        )
        processing_label = self._t(
            "Облако"
            if self._cloud_processing_active()
            else "Локально"
        )
        text = (
            f"{processing_label} · STT файлы {model_label} · {device_label} "
            f"· {runtime.label} · workers {workers} · live {live_model_label} "
            f"· diarization {self.transcription_settings.diarization_backend} "
            f"· AI {backend_label} · {summary_label}"
            f"{local_gguf_label} · context {self.summary_settings.context_tokens}"
        )
        self.settings_summary_label.setText(text)
        local_path = (
            f"\nLocal GGUF: {self.summary_settings.local_gguf_path}"
            if self.summary_settings.local_gguf_path
            else ""
        )
        self.settings_summary_label.setToolTip(
            f"Обработка: {processing_label}\n{runtime.reason}\nWorker limit: "
            f"{self.transcription_settings.worker_limit or 'auto'}\n"
            f"AI: {self.summary_settings.backend}/{self.summary_settings.model_name} · "
            f"{self._settings_device_label(self.summary_settings)}"
            f" · context {self.summary_settings.context_tokens} tokens"
            f"\nDownloads: {self.model_download_settings.route_mode}/"
            f"{self.model_download_settings.profile}"
            f"{local_path}"
        )
        self.runtime_label.setText(runtime.label)
        self.runtime_label.setToolTip(runtime.reason)

    def _effective_summary_backend(self, backend: str | None = None) -> str:
        resolved = resolve_summary_backend(
            backend if backend is not None else self.summary_settings.backend
        )
        if resolved == SUMMARY_BACKEND_OLLAMA and not ollama_service_available():
            return SUMMARY_BACKEND_BUILTIN_GGUF
        return resolved

    def _make_meter(self, label: str, object_name: str):
        meter = QProgressBar()
        meter.setObjectName(object_name)
        meter.setRange(0, 100)
        meter.setValue(0)
        meter.setFormat(self._t(f"{label}: ожидание"))
        return meter

    def _refresh_activity_bars(self) -> None:
        self._update_meter("self", self.input_meter, "Вход")
        self._update_meter("remote", self.output_meter, "Выход")

    def _update_meter(self, source: Source, meter, label: str) -> None:
        now = time.time()
        updates = [
            update
            for (update_source, _), update in self._activity_by_device.items()
            if update_source == source
            and now - update.updated_at <= ACTIVITY_IDLE_SECONDS
        ]
        if not self._listening or not updates:
            meter.setValue(0)
            meter.setFormat(self._t(f"{label}: ожидание"))
            return

        if any(update.is_voice for update in updates):
            meter.setValue(0)
            confidence = max(update.speech_probability for update in updates)
            meter.setFormat(
                self._t(f"{label}: голос {round(confidence * 100)}%")
            )
            return

        recording_updates = [update for update in updates if update.recording]
        if not recording_updates:
            max_level = max(update.rms_level for update in updates)
            max_confidence = max(update.speech_probability for update in updates)
            meter.setValue(max(0, min(100, round(max_level * 100))))
            meter.setFormat(
                self._t(
                    f"{label}: уровень {round(max_level * 100)}% / "
                    f"речь {round(max_confidence * 100)}%"
                )
            )
            return

        progress = max(update.progress_percent for update in recording_updates)
        meter.setValue(progress)
        meter.setFormat(self._t(f"{label}: тишина {progress}%"))

    def _load_speakers(self) -> None:
        speakers = self.repository.list_speakers()
        self.speakers_table.setRowCount(len(speakers))
        for row_index, speaker in enumerate(speakers):
            values = [
                str(speaker.id),
                _localized_speaker_name(speaker.display_name, self._t),
                _localized_speaker_name(speaker.canonical_display_name, self._t),
                str(speaker.utterance_count),
                str(speaker.voiceprint_count),
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.UserRole, speaker.id)
                self.speakers_table.setItem(row_index, column, item)
        self.speakers_table.resizeColumnsToContents()

    @Slot()
    def _create_new_dialog(self) -> None:
        if self._edit_session is not None and not self._resolve_pending_edit():
            return
        if self._is_busy():
            self._show_info("Остановите текущую операцию перед созданием диалога.")
            return
        title, ok = self._get_text(
            "Название диалога:",
            text=self._t(f"Созвон {datetime.now().strftime('%d.%m %H:%M')}"),
        )
        if not ok:
            return
        try:
            dialog = self.repository.create_dialog(title)
        except Exception as exc:
            self._show_warning(str(exc))
            return
        self._load_dialogs(select_dialog_id=dialog.id, load_chat=True)

    @Slot()
    def _rename_selected_dialog(self) -> None:
        if self._edit_session is not None and not self._resolve_pending_edit():
            return
        if self._is_busy():
            self._show_info("Остановите текущую операцию перед переименованием диалога.")
            return
        if self._active_dialog_id is None:
            self._show_info("Выберите диалог.")
            return
        current_title = ""
        for dialog in self.repository.list_dialogs():
            if dialog.id == self._active_dialog_id:
                current_title = dialog.title
                break
        new_title, ok = self._get_text("Название диалога:", text=current_title)
        if not ok:
            return
        try:
            dialog = self.repository.rename_dialog(self._active_dialog_id, new_title)
        except Exception as exc:
            self._show_warning(str(exc))
            return
        self._load_dialogs(select_dialog_id=dialog.id, load_chat=False)

    @Slot()
    def _delete_selected_dialog(self) -> None:
        if self._edit_session is not None and not self._resolve_pending_edit():
            return
        if self._is_busy():
            self._show_info("Остановите текущую операцию перед удалением диалога.")
            return
        if self._active_dialog_id is None:
            self._show_info("Выберите диалог.")
            return
        title = ""
        for dialog in self.repository.list_dialogs():
            if dialog.id == self._active_dialog_id:
                title = dialog.title
                break
        if not self._confirm(
            f"Удалить диалог «{title}» навсегда?\n"
            "Текст, timestamps и voiceprints этого диалога будут удалены."
        ):
            return
        deleted_id = self._active_dialog_id
        try:
            self.repository.delete_dialog(deleted_id)
        except Exception as exc:
            self._show_warning(str(exc))
            return
        if self._active_dialog_id == deleted_id:
            self._active_dialog_id = None
        self._load_dialogs(load_chat=True)
        self._load_speakers()

    @Slot()
    def _recognize_media(self) -> None:
        if self._edit_session is not None and not self._resolve_pending_edit():
            return
        if self._is_busy():
            self._show_info("Остановите текущую операцию перед импортом медиа.")
            return
        missing_tools = missing_media_tools()
        if missing_tools:
            self._show_warning(
                "Для распознавания файлов нужны ffmpeg и ffprobe.\n"
                "Установите их командой: sudo apt install ffmpeg\n"
                f"Сейчас не найдено: {', '.join(missing_tools)}"
            )
            return

        target_kind, ok = self._get_item("Что распознать:", ["Файл", "Папка"])
        if not ok:
            return

        if target_kind == "Файл":
            selected_path, _ = QFileDialog.getOpenFileName(
                self,
                APP_NAME,
                "",
                media_filter(),
            )
            if not selected_path:
                return
            root = Path(selected_path)
            files = discover_media_files(root)
            if not files:
                self._show_info("Выбранный файл не похож на поддерживаемое медиа.")
                return
            self._ensure_model_loaded_then(
                "распознавания файла",
                lambda root=root: self._create_file_import_after_model(root),
                model_size=self.transcription_settings.model_size,
            )
            return

        selected_dir = QFileDialog.getExistingDirectory(self, APP_NAME, "")
        if not selected_dir:
            return
        root = Path(selected_dir)
        files = discover_media_files(root)
        if not files:
            self._show_info("В выбранной папке не найдено поддерживаемых медиафайлов.")
            return

        mode, ok = self._get_item(
            "Как импортировать папку:",
            ["Каждый файл = отдельный диалог", "Вся папка = один диалог"],
        )
        if not ok:
            return

        recognized_at = datetime.now()
        self._ensure_model_loaded_then(
            "распознавания папки",
            lambda root=root, files=files, mode=mode, recognized_at=recognized_at: (
                self._create_folder_import_after_model(
                    root,
                    files,
                    mode,
                    recognized_at,
                )
            ),
            model_size=self.transcription_settings.model_size,
        )

    def _create_file_import_after_model(self, root: Path) -> None:
        try:
            recognized_at = datetime.now()
            plans = self._choose_media_audio_plans(root)
            if plans is None:
                return
            items: list[MediaImportQueueItem] = []
            first_dialog_id: int | None = None
            multiple_sources = len(plans) > 1
            for plan in plans:
                include_source_label = (
                    multiple_sources or plan.reason != "primary_downmix"
                )
                source_name = (
                    f"{root.stem} · {plan.label}"
                    if include_source_label
                    else root.stem
                )
                dialog = self.repository.create_dialog(
                    recognition_dialog_title(source_name, recognized_at)
                )
                first_dialog_id = first_dialog_id or dialog.id
                relative_path = self._relative_path_for_audio_plan(
                    Path(root.name),
                    plan,
                    include_label=include_source_label,
                )
                items.append(
                    MediaImportQueueItem(
                        root,
                        relative_path,
                        dialog.id,
                        audio_plan=plan,
                    )
                )
            self._start_media_import(
                items,
                single_dialog=False,
                select_dialog_id=first_dialog_id,
            )
        except Exception as exc:
            self._show_warning(str(exc))

    def _choose_media_audio_plans(
        self,
        media_path: Path,
    ) -> list[AudioExtractionPlan] | None:
        streams = probe_media_audio_streams(media_path)
        if not streams:
            return [AudioExtractionPlan(stream_index=None)]
        primary = preferred_audio_stream(streams)
        if primary is None:
            return [AudioExtractionPlan(stream_index=None)]
        if len(streams) == 1 and primary.channels == 1:
            return plan_audio_extractions(streams)

        auto_choice = "Авто: основная аудиодорожка · mono mix"
        choices = [auto_choice]
        actions: dict[str, tuple[str, AudioStreamInfo | None]] = {
            auto_choice: ("auto", primary)
        }
        if len(streams) > 1:
            all_choice = "Все аудиодорожки · отдельные диалоги"
            choices.append(all_choice)
            actions[all_choice] = ("all", None)
        for stream in streams:
            mix_choice = f"Только {stream.display_label} · mono mix"
            choices.append(mix_choice)
            actions[mix_choice] = ("mix", stream)
            if stream.channels == 2:
                split_choice = (
                    f"Только {stream.display_label} · "
                    "L/R в отдельные диалоги"
                )
                choices.append(split_choice)
                actions[split_choice] = ("split", stream)
        selected, ok = self._get_item(
            "Как импортировать аудио из контейнера:",
            choices,
        )
        if not ok:
            return None
        action, stream = actions[selected]
        if action == "all":
            return plan_audio_extractions(streams, include_all_streams=True)
        if action == "split" and stream is not None:
            return plan_audio_extractions([stream], force_channel_split=True)
        if action == "mix" and stream is not None:
            return [
                replace(plan, reason="explicit_stream")
                for plan in plan_audio_extractions([stream])
            ]
        # Different L/R waveforms do not necessarily mean different people:
        # an ordinary stereo room recording or music is different too.  Keep
        # auto mode conservative and split only after the explicit L/R choice.
        return plan_audio_extractions(streams)

    @staticmethod
    def _relative_path_for_audio_plan(
        relative_path: Path,
        plan: AudioExtractionPlan,
        *,
        include_label: bool,
    ) -> Path:
        if not include_label:
            return relative_path
        safe_label = (
            plan.label.replace("/", "-").replace("\\", "-").strip()[:96]
        )
        return relative_path.with_name(
            f"{relative_path.stem} [{safe_label}]{relative_path.suffix}"
        )

    @staticmethod
    def _primary_audio_plan(media_path: Path) -> AudioExtractionPlan:
        streams = probe_media_audio_streams(media_path)
        return plan_audio_extractions(streams)[0]

    def _create_folder_import_after_model(
        self,
        root: Path,
        files: list[Path],
        mode: str,
        recognized_at: datetime,
    ) -> None:
        try:
            if mode == "Вся папка = один диалог":
                dialog_title = recognition_dialog_title(root.name, recognized_at)
                dialog = self.repository.create_dialog(dialog_title)
                items = [
                    MediaImportQueueItem(
                        file,
                        file.relative_to(root),
                        dialog.id,
                        audio_plan=self._primary_audio_plan(file),
                    )
                    for file in files
                ]
                self._start_media_import(
                    items,
                    single_dialog=True,
                    select_dialog_id=dialog.id,
                )
                return

            items = []
            first_dialog_id: int | None = None
            for file in files:
                relative_path = file.relative_to(root)
                dialog = self.repository.create_dialog(
                    recognition_dialog_title(
                        relative_path.with_suffix("").as_posix(),
                        recognized_at,
                    )
                )
                first_dialog_id = first_dialog_id or dialog.id
                items.append(
                    MediaImportQueueItem(
                        file,
                        relative_path,
                        dialog.id,
                        audio_plan=self._primary_audio_plan(file),
                    )
                )
            self._start_media_import(
                items,
                single_dialog=False,
                select_dialog_id=first_dialog_id,
            )
        except Exception as exc:
            self._show_warning(str(exc))

    def _start_media_import(
        self,
        items: list[MediaImportQueueItem],
        single_dialog: bool,
        select_dialog_id: int | None,
    ) -> None:
        if not items:
            self._show_info("Нет файлов для импорта.")
            return
        prepared_items = self._prepare_media_import_items(items)
        self._media_import_queue = list(prepared_items)
        self._media_import_total = len(items)
        self._media_import_done_count = 0
        self._media_import_single_dialog = single_dialog
        self._media_import_base_started_at = time.time()
        self._media_import_timeline_offset = 0.0
        self._media_import_warnings = []
        self._media_import_current_item = None
        self._media_current_duration_seconds = 0.0
        self._media_current_turn_total = 0
        self._media_current_turn_done = 0
        self._cleanup_current_media_audio()
        self._runtime_for_model(self.model_combo.currentText())
        self._refresh_media_import_worker_limit(self.model_combo.currentText())
        self._reset_media_adaptive_workers()
        self._media_import_warmed_turn_slots = 0
        self._media_import_completed_weight = 0.0
        self._media_import_total_weight = sum(
            self._media_item_weight(item) for item in prepared_items
        )
        self._media_import_item_by_job.clear()
        self._media_turn_queue = []
        self._media_active_turns = {}
        self._media_turn_submission_generation.clear()
        self._cloud_media_turn_keys.clear()
        self._cloud_media_futures.clear()
        self._media_telemetry_by_job.clear()
        self._import_paused = False
        self._import_stop_requested = False
        self._media_import_pause_reason = None
        self._media_import_stop_reason = None
        self._cloud_operation_active = self._cloud_processing_active()
        self._importing_media = True
        self.media_import_progress.show()
        self._update_media_import_progress("анализ голосов")
        self._load_dialogs(select_dialog_id=select_dialog_id, load_chat=True)
        self._refresh_transport_state()
        logger.info(
            "media import resources model=%s runtime=%s reason=%s cpu_count=%s available_memory_mb=%s target_workers=%s adaptive_limit=%s unsafe=%s files=%s",
            self.model_combo.currentText(),
            self._runtime_for_model(self.model_combo.currentText()).label,
            self._runtime_for_model(self.model_combo.currentText()).reason,
            os.cpu_count(),
            available_memory_mb(),
            self._media_import_max_inflight_turns,
            self._media_import_adaptive_limit,
            unsafe_transcription_workers_allowed(),
            len(prepared_items),
        )
        try:
            self.media_import.start()
            self.transcription.start()
        except Exception as exc:
            logger.exception("failed to start media import services")
            self._finish_media_import()
            self._show_critical(str(exc))
            return
        self._submit_next_media_file()

    def _submit_next_media_file(self) -> None:
        if self._import_stop_requested:
            self._finish_media_import(stopped=True)
            return
        if self._import_paused:
            self._set_status("Импорт на паузе")
            self._refresh_transport_state()
            return
        if not self._media_import_queue:
            self._finish_media_import()
            return
        item = self._media_import_queue.pop(0)
        job_id = self._new_job_id("media")
        item = replace(item, job_id=job_id)
        self._media_import_current_item = item
        self._media_import_item_by_job[job_id] = item
        self._media_telemetry_by_job[job_id] = MediaImportTelemetry()
        self._job_dialog_ids[job_id] = item.dialog_id
        current_index = self._media_import_done_count + 1
        self._set_status(
            f"Импорт {current_index}/{self._media_import_total}: "
            f"{item.relative_path.name} · {self.model_combo.currentText()} "
            f"· {self._runtime_for_model(self.model_combo.currentText()).label} "
            f"· workers {self._media_import_adaptive_limit}→{self._media_import_max_inflight_turns} · adaptive"
        )
        self._update_media_import_progress("анализ голосов", item.relative_path.name)
        timeline_started_at = (
            self._media_import_base_started_at
            if self._media_import_single_dialog
            else time.time()
        )
        timeline_offset = (
            self._media_import_timeline_offset
            if self._media_import_single_dialog
            else 0.0
        )
        try:
            future = self.media_import.submit_analysis(
                item.media_path,
                item.relative_path,
                timeline_started_at,
                timeline_offset,
                dialog_id=item.dialog_id,
                job_id=job_id,
                file_index=current_index,
                audio_plan=item.audio_plan,
            )
        except Exception as exc:
            logger.exception("failed to submit media analysis file=%s", item.relative_path)
            self.signals.media_import_failed.emit((item, str(exc)))
            return
        future.add_done_callback(
            lambda done, queue_item=item: self._on_media_analysis_future_done(
                done,
                queue_item,
            )
        )

    def _on_media_analysis_future_done(
        self,
        future: concurrent.futures.Future[MediaFileAnalysis],
        item: MediaImportQueueItem,
    ) -> None:
        try:
            result = future.result()
        except Exception as exc:
            logger.exception("media analysis future failed file=%s", item.relative_path)
            self.signals.media_import_failed.emit((item, str(exc)))
        else:
            self.signals.media_analysis_ready.emit((item, result))

    @Slot(object)
    def _on_media_analysis_ready(self, payload) -> None:  # type: ignore[no-untyped-def]
        if self._closing:
            if isinstance(payload, tuple) and len(payload) == 2:
                self._remove_temporary_audio_path(
                    getattr(payload[1], "temporary_audio_path", None)
                )
            return
        self._drain_processing_events()
        item, analysis = payload
        current = self._media_import_current_item
        if (
            current is None
            or current.job_id is None
            or item.job_id != current.job_id
        ):
            self._remove_temporary_audio_path(analysis.temporary_audio_path)
            logger.info("ignoring orphan media analysis job_id=%s", item.job_id)
            return
        self._media_current_temp_audio_path = (
            Path(analysis.temporary_audio_path)
            if analysis.temporary_audio_path
            else None
        )
        self._media_import_warnings.extend(analysis.warnings)
        if self._import_stop_requested:
            self._finish_media_import(stopped=True)
            return
        if item.job_id is None:
            self._cleanup_current_media_audio()
            self._media_import_done_count += 1
            self._submit_next_media_file()
            return
        turns = self._coalesce_speaker_turns(
            item.job_id,
            analysis.turns,
            allow_short_neural_clusters=True,
        )
        try:
            self.repository.record_media_diarization(
                dialog_id=item.dialog_id,
                job_id=item.job_id,
                media_path=analysis.media_path,
                relative_path=analysis.relative_path,
                duration_seconds=analysis.duration_seconds,
                backend=analysis.diarization_backend,
                model_revision=analysis.diarization_model_revision,
                activities=analysis.speaker_activities,
                assignments=self._job_speaker_assignments.get(item.job_id, {}),
            )
        except Exception as exc:
            logger.exception(
                "failed to persist media diarization job_id=%s",
                item.job_id,
            )
            if analysis.diarization_backend == COMMUNITY_BACKEND:
                message = (
                    "Не удалось сохранить данные диаризации Community-1. "
                    "Импорт остановлен, чтобы не объединить реплики "
                    f"разных говорящих: {exc}"
                )
                self._media_import_warnings.append(message)
                self._media_import_stop_reason = message
                self._import_stop_requested = True
                self._finish_media_import(stopped=True)
                self._show_warning(message)
                return
        self._media_current_duration_seconds = max(0.0, analysis.duration_seconds)
        use_attributed_file = should_use_attributed_media(
            turns,
            analysis.duration_seconds,
        )
        chunks_enabled_for_model = (
            ATTRIBUTED_CHUNKS_ENABLED
            or transcription_model_spec(self.model_combo.currentText()).backend
            == TRANSCRIPTION_BACKEND_NEMO_SPEECH
        )
        use_attributed_chunks = (
            chunks_enabled_for_model
            and should_use_attributed_chunks(
                turns,
                analysis.duration_seconds,
            )
        )
        use_single_attributed_job = use_attributed_file or use_attributed_chunks
        self._media_current_turn_total = (
            1 if use_single_attributed_job else len(turns)
        )
        self._media_current_turn_done = 0
        telemetry = self._media_telemetry_by_job.setdefault(
            item.job_id,
            MediaImportTelemetry(),
        )
        telemetry.planned_turns = len(turns)
        logger.info(
            "media turns planned job_id=%s file=%s turns=%s",
            item.job_id,
            item.relative_path.as_posix(),
            len(turns),
        )
        if not turns:
            self._complete_current_media_file()
            return
        file_index = self._media_import_done_count + 1
        if use_attributed_file:
            self._media_turn_queue = [
                MediaTurnQueueItem(
                    media_item=item,
                    turn=turns[0],
                    turn_index=1,
                    total_turns=1,
                    file_index=file_index,
                    mode="attributed_file",
                    attribution_turns=tuple(turns),
                )
            ]
            progress_detail = f"{item.relative_path.name} · цельная запись"
        elif use_attributed_chunks:
            self._media_turn_queue = [
                MediaTurnQueueItem(
                    media_item=item,
                    turn=turns[0],
                    turn_index=1,
                    total_turns=1,
                    file_index=file_index,
                    mode="attributed_chunks",
                    attribution_turns=tuple(turns),
                )
            ]
            progress_detail = (
                f"{item.relative_path.name} · контекстные блоки"
            )
        else:
            self._media_turn_queue = [
                MediaTurnQueueItem(
                    media_item=item,
                    turn=turn,
                    turn_index=index,
                    total_turns=len(turns),
                    file_index=file_index,
                )
                for index, turn in enumerate(turns, start=1)
            ]
            progress_detail = (
                f"{item.relative_path.name} · {len(turns)} фрагментов"
            )
            if (
                chunks_enabled_for_model
                and analysis.duration_seconds > MAX_ATTRIBUTED_MEDIA_SECONDS
            ):
                self._media_import_warnings.append(
                    f"{item.relative_path.as_posix()}: длинная запись "
                    "не содержит ссылок на исходное аудио; "
                    "использую режим по репликам"
                )
        self._update_media_import_progress("транскрибация", progress_detail)
        self._submit_media_turns()

    def _coalesce_speaker_turns(
        self,
        job_id: str,
        turns: list[SpeakerTurn],
        *,
        allow_short_neural_clusters: bool,
    ) -> list[SpeakerTurn]:
        if job_id not in self._job_speaker_assignments:
            cluster_results = turns_to_assignment_results(turns)
            if cluster_results:
                plan = self.repository.plan_speaker_clusters(
                    cluster_results,
                    dialog_id=self._job_dialog_ids.get(job_id),
                    allow_short_neural_clusters=allow_short_neural_clusters,
                )
                self._job_speaker_assignments[job_id] = dict(plan.assignments)
                self._job_provisional_speaker_clusters[job_id] = set(
                    plan.provisional_cluster_ids
                )
            else:
                self._job_speaker_assignments[job_id] = {}
                self._job_provisional_speaker_clusters[job_id] = set()
        if len(turns) <= 1:
            return split_long_turns(turns)
        if all(
            turn.diarization_backend == "pyannote-community-1"
            for turn in turns
        ):
            # Community-1 exclusive boundaries are authoritative.  The
            # legacy coalescer is allowed to absorb weak, different-speaker
            # interjections and would therefore corrupt this timeline.
            return split_long_turns(turns)
        assignments = self._job_speaker_assignments.get(job_id, {})
        dialog_id = self._job_dialog_ids.get(job_id)
        vectors_by_key: dict[tuple[float, ...], list[float]] = {}
        for turn in turns:
            vector = turn.clustering_voiceprint or turn.speaker_voiceprint
            if vector is None:
                continue
            key = tuple(round(value, 6) for value in vector)
            vectors_by_key.setdefault(key, vector)
        keys = list(vectors_by_key)
        score_rows = self.repository.score_voiceprints_against_speakers(
            [vectors_by_key[key] for key in keys],
            dialog_id=dialog_id,
        )
        score_cache = dict(zip(keys, score_rows))

        def profile_scores(vector: list[float]) -> list[tuple[int, float, bool]]:
            key = tuple(round(value, 6) for value in vector)
            return score_cache.get(key, [])

        return split_long_turns(
            SpeakerTurnCoalescer().coalesce(
                turns,
                cluster_assignments=assignments,
                speaker_profile_scores=profile_scores,
            )
        )

    def _submit_media_turns(self) -> None:
        if self._import_stop_requested:
            if not self._media_active_turns:
                self._finish_media_import(stopped=True)
            return
        if getattr(self, "_cloud_local_fallback_pending", False):
            self._set_status("Подготовка локальной модели для продолжения импорта")
            self._refresh_transport_state()
            return
        if self._import_paused:
            self._set_status(self._media_import_pause_reason or "Импорт на паузе")
            self._refresh_transport_state()
            return
        while (
            self._media_turn_queue
            and len(self._media_active_turns) < self._media_import_adaptive_limit
        ):
            next_active_count = len(self._media_active_turns) + 1
            memory_block_reason = self._media_submit_memory_block_reason(
                next_active_count
            )
            if memory_block_reason and not self._media_import_memory_warning_shown:
                logger.warning(
                    "media import continuing past soft memory guard reason=%s active=%s adaptive=%s target=%s available_memory_mb=%s",
                    memory_block_reason,
                    len(self._media_active_turns),
                    self._media_import_adaptive_limit,
                    self._media_import_max_inflight_turns,
                    available_memory_mb(),
                )
                self._media_import_memory_warning_shown = True
                self._media_import_warnings.append(memory_block_reason)
                self._set_status(f"{memory_block_reason} Продолжаю adaptive ramp-up.")
            turn_item = self._media_turn_queue.pop(0)
            item = turn_item.media_item
            if item.job_id is None:
                continue
            key = (item.job_id, turn_item.turn_index)
            generation = self._media_turn_submission_generation.get(key, 0) + 1
            self._media_turn_submission_generation[key] = generation
            self._media_active_turns[key] = turn_item
            if self._cloud_routing_active():
                self._cloud_media_turn_keys.add(key)
                cloud_audio = (
                    tuple(turn_item.attribution_turns)
                    if turn_item.mode in {"attributed_file", "attributed_chunks"}
                    else (turn_item.turn,)
                )
                self._submit_cloud_transcription(
                    context="media_turn",
                    dialog_id=item.dialog_id,
                    job_id=item.job_id,
                    audio=cloud_audio,
                    kind="media_import",
                    operation_key=key,
                )
                self._media_import_warmed_turn_slots = max(
                    self._media_import_warmed_turn_slots,
                    len(self._media_active_turns),
                )
                self._media_import_max_reached_workers = max(
                    self._media_import_max_reached_workers,
                    len(self._media_active_turns),
                )
                continue
            try:
                if turn_item.mode == "attributed_file":
                    future = self.transcription.submit_attributed_media(
                        list(turn_item.attribution_turns),
                        dialog_id=item.dialog_id,
                        job_id=item.job_id,
                        label=item.relative_path.as_posix(),
                        duration_seconds=self._media_current_duration_seconds,
                    )
                elif turn_item.mode == "attributed_chunks":
                    future = self.transcription.submit_attributed_chunks(
                        list(turn_item.attribution_turns),
                        dialog_id=item.dialog_id,
                        job_id=item.job_id,
                        label=item.relative_path.as_posix(),
                        duration_seconds=self._media_current_duration_seconds,
                    )
                else:
                    future = self.transcription.submit_turn(
                        turn_item.turn,
                        dialog_id=item.dialog_id,
                        job_id=item.job_id,
                        turn_index=turn_item.turn_index,
                        total_turns=turn_item.total_turns,
                        file_index=turn_item.file_index,
                        label=item.relative_path.as_posix(),
                    )
            except Exception as exc:
                logger.exception("failed to submit media turn key=%s", key)
                memory_failure = self._is_memory_pool_failure(exc)
                if turn_item.mode == "attributed_chunks" or memory_failure:
                    self.signals.media_turn_failed.emit(
                        (
                            key,
                            generation,
                            self._memory_failure_message(exc)
                            if memory_failure
                            else str(exc),
                            memory_failure,
                        )
                    )
                else:
                    self._media_active_turns.pop(key, None)
                    self.signals.media_import_failed.emit((item, str(exc)))
                return
            self._media_import_warmed_turn_slots = max(
                self._media_import_warmed_turn_slots,
                len(self._media_active_turns),
            )
            self._media_import_max_reached_workers = max(
                self._media_import_max_reached_workers,
                len(self._media_active_turns),
            )
            def handle_done(
                done,  # type: ignore[no-untyped-def]
                queue_key=key,
                submission_generation=generation,
            ) -> None:
                self._on_media_turn_future_done(
                    done,
                    queue_key,
                    submission_generation,
                )

            future.add_done_callback(handle_done)
        self._refresh_processing_progress()

    def _retry_media_turn_locally(self, key: object) -> None:
        if not isinstance(key, tuple) or len(key) != 2:
            return
        turn_item = self._media_active_turns.get(key)
        if turn_item is None:
            return
        job_id = str(key[0])
        generation = self._media_turn_submission_generation.get(key, 0)
        try:
            if turn_item.mode == "attributed_file":
                future = self.transcription.submit_attributed_media(
                    list(turn_item.attribution_turns),
                    dialog_id=turn_item.media_item.dialog_id,
                    job_id=job_id,
                    label=turn_item.media_item.relative_path.as_posix(),
                    duration_seconds=self._media_current_duration_seconds,
                )
            elif turn_item.mode == "attributed_chunks":
                future = self.transcription.submit_attributed_chunks(
                    list(turn_item.attribution_turns),
                    dialog_id=turn_item.media_item.dialog_id,
                    job_id=job_id,
                    label=turn_item.media_item.relative_path.as_posix(),
                    duration_seconds=self._media_current_duration_seconds,
                )
            else:
                future = self.transcription.submit_turn(
                    turn_item.turn,
                    dialog_id=turn_item.media_item.dialog_id,
                    job_id=job_id,
                    turn_index=turn_item.turn_index,
                    total_turns=turn_item.total_turns,
                    file_index=turn_item.file_index,
                    label=turn_item.media_item.relative_path.as_posix(),
                )
        except Exception as exc:
            self.signals.media_turn_failed.emit((key, generation, str(exc), False))
            return
        future.add_done_callback(
            lambda done: self._on_media_turn_future_done(done, key, generation)
        )

    def _on_media_turn_future_done(
        self,
        future: concurrent.futures.Future[
            TranscriptionResult | list[TranscriptionResult]
        ],
        key: tuple[str, int],
        generation: int,
    ) -> None:
        try:
            result = future.result()
        except Exception as exc:
            logger.exception("media turn failed key=%s", key)
            cancelled = isinstance(exc, concurrent.futures.CancelledError)
            fatal = self._is_memory_pool_failure(exc)
            message = self._memory_failure_message(exc) if fatal else str(exc)
            self.signals.media_turn_failed.emit(
                (key, generation, message, fatal, cancelled)
            )
        else:
            self.signals.media_turn_ready.emit((key, generation, result))

    @Slot(object)
    def _on_media_turn_ready(self, payload) -> None:  # type: ignore[no-untyped-def]
        if self._closing:
            return
        if len(payload) == 3:
            key, generation, output = payload
            if generation != self._media_turn_submission_generation.get(key):
                logger.info(
                    "ignoring stale media turn result key=%s generation=%s current=%s",
                    key,
                    generation,
                    self._media_turn_submission_generation.get(key),
                )
                return
        else:
            key, output = payload
        turn_item = self._media_active_turns.pop(key, None)
        if turn_item is None:
            logger.info("ignoring orphan media turn result key=%s", key)
            return
        self._drain_processing_events()
        telemetry = self._media_telemetry_by_job.setdefault(
            key[0],
            MediaImportTelemetry(),
        )
        if turn_item.mode in {"attributed_file", "attributed_chunks"}:
            results = output if isinstance(output, list) else [output]
            indexed_results = [
                (result_index, len(results), result)
                for result_index, result in enumerate(results, start=1)
            ]
        else:
            legacy_results = output if isinstance(output, list) else [output]
            if len(legacy_results) > 1:
                logger.error(
                    "legacy media turn returned multiple results key=%s count=%s; "
                    "keeping the first result",
                    key,
                    len(legacy_results),
                )
            indexed_results = [
                (
                    turn_item.turn_index,
                    turn_item.total_turns,
                    legacy_results[0],
                )
            ] if legacy_results else []
        telemetry.completed_turns += len(indexed_results)
        for result_index, total_results, result in indexed_results:
            event = TranscribedTurnResult(
                job_id=key[0],
                dialog_id=turn_item.media_item.dialog_id,
                result=result,
                file_index=turn_item.file_index,
                turn_index=result_index,
                total_turns=total_results,
            )
            self._handle_transcribed_turn(event)
            if not result.text:
                telemetry.empty_turns += 1
        self._media_current_turn_done += 1
        self._record_media_turn_success()
        self._update_media_turn_progress(turn_item)
        if self._import_stop_requested:
            if not self._media_active_turns:
                self._finish_media_import(stopped=True)
            return
        if self._media_current_turn_done >= self._media_current_turn_total:
            self._complete_current_media_file()
            return
        self._submit_media_turns()

    def _record_media_turn_success(self) -> None:
        if not self._importing_media:
            return
        self._media_import_last_stable_worker_limit = max(
            self._media_import_last_stable_worker_limit,
            self._media_import_adaptive_limit,
        )
        if self._media_import_adaptive_limit >= self._media_import_max_inflight_turns:
            return
        previous = self._media_import_adaptive_limit
        self._media_import_adaptive_limit += 1
        self._media_import_max_reached_workers = max(
            self._media_import_max_reached_workers,
            self._media_import_adaptive_limit,
        )
        self._set_status(
            f"Adaptive workers: {previous}→{self._media_import_adaptive_limit} "
            f"из {self._media_import_max_inflight_turns}"
        )
        logger.info(
            "media adaptive workers increased previous=%s current=%s target=%s stable=%s available_memory_mb=%s",
            previous,
            self._media_import_adaptive_limit,
            self._media_import_max_inflight_turns,
            self._media_import_last_stable_worker_limit,
            available_memory_mb(),
        )

    @Slot(object)
    def _on_media_turn_failed(self, payload) -> None:  # type: ignore[no-untyped-def]
        if self._closing:
            return
        key = payload[0]
        if len(payload) >= 4 and isinstance(payload[1], int):
            generation = payload[1]
            message = payload[2]
            rest = payload[3:]
            if generation != self._media_turn_submission_generation.get(key):
                logger.info(
                    "ignoring stale media turn failure key=%s generation=%s current=%s",
                    key,
                    generation,
                    self._media_turn_submission_generation.get(key),
                )
                return
        else:
            message = payload[1]
            rest = payload[2:]
        fatal = bool(rest[0]) if rest else False
        cancelled = bool(rest[1]) if len(rest) > 1 else False
        turn_item = self._media_active_turns.pop(key, None)
        if turn_item is None:
            logger.info("ignoring orphan media turn failure key=%s message=%s", key, message)
            return
        if turn_item.mode == "attributed_chunks":
            if cancelled and self._import_stop_requested:
                self._finish_media_import(stopped=True)
                return
            self._media_import_warnings.append(
                f"{turn_item.media_item.relative_path.as_posix()}: "
                "контекстное распознавание не завершено; "
                f"повторяю по репликам: {message}"
            )
            if fatal:
                self._handle_media_turn_memory_failure(key, turn_item, str(message))
            else:
                self._fallback_attributed_job_to_turns(
                    key,
                    turn_item,
                    str(message),
                    restart_transcription=False,
                )
            return
        if fatal:
            self._handle_media_turn_memory_failure(key, turn_item, str(message))
            return
        telemetry = self._media_telemetry_by_job.setdefault(
            key[0],
            MediaImportTelemetry(),
        )
        telemetry.completed_turns += 1
        telemetry.failed_turns += 1
        self._mark_turn_terminal(
            key[0],
            turn_item.turn_index,
            turn_item.total_turns,
        )
        self._media_current_turn_done += 1
        self._media_import_warnings.append(
            f"{turn_item.media_item.relative_path.as_posix()} turn {turn_item.turn_index}: {message}"
        )
        self._update_media_turn_progress(turn_item)
        if self._import_stop_requested:
            if not self._media_active_turns:
                self._finish_media_import(stopped=True)
            return
        if self._media_current_turn_done >= self._media_current_turn_total:
            self._complete_current_media_file()
            return
        self._submit_media_turns()

    def _fallback_attributed_job_to_turns(
        self,
        failed_key: tuple[str, int],
        failed_turn_item: MediaTurnQueueItem,
        message: str,
        *,
        restart_transcription: bool,
    ) -> None:
        legacy_turns = list(failed_turn_item.attribution_turns)
        if not legacy_turns:
            self._import_stop_requested = True
            self._media_import_stop_reason = (
                "Не удалось восстановить реплики для безопасного режима"
            )
            self._finish_media_import(stopped=True)
            return
        self._media_active_turns.clear()
        self._media_current_turn_total = len(legacy_turns)
        self._media_current_turn_done = 0
        telemetry = self._media_telemetry_by_job.setdefault(
            failed_key[0],
            MediaImportTelemetry(),
        )
        telemetry.planned_turns = len(legacy_turns)
        self._media_turn_queue = [
            MediaTurnQueueItem(
                media_item=failed_turn_item.media_item,
                turn=turn,
                turn_index=index,
                total_turns=len(legacy_turns),
                file_index=failed_turn_item.file_index,
            )
            for index, turn in enumerate(legacy_turns, start=1)
        ] + self._media_turn_queue
        self._media_import_adaptive_limit = 1
        self._media_import_last_stable_worker_limit = 1
        self._media_import_warmed_turn_slots = 0
        logger.warning(
            "attributed transcription failed; falling back atomically to "
            "per-turn mode job_id=%s mode=%s turns=%s restart=%s message=%s",
            failed_key[0],
            failed_turn_item.mode,
            len(legacy_turns),
            restart_transcription,
            message,
        )
        self._set_status(
            f"Перехожу на безопасный режим: {len(legacy_turns)} реплик"
        )
        if restart_transcription:
            self._restart_transcription_after_memory_failure()
        self._refresh_transport_state()
        self._submit_media_turns()

    def _handle_media_turn_memory_failure(
        self,
        failed_key: tuple[str, int],
        failed_turn_item: MediaTurnQueueItem,
        message: str,
    ) -> None:
        telemetry = self._media_telemetry_by_job.setdefault(
            failed_key[0],
            MediaImportTelemetry(),
        )
        telemetry.oom_events += 1
        self._media_import_oom_events += 1
        self._media_import_warnings.append(
            f"{failed_turn_item.media_item.relative_path.as_posix()} turn "
            f"{failed_turn_item.turn_index}: RAM предел, повторю безопаснее"
        )
        if failed_turn_item.mode in {"attributed_file", "attributed_chunks"}:
            self._fallback_attributed_job_to_turns(
                failed_key,
                failed_turn_item,
                message,
                restart_transcription=True,
            )
            return
        if self._media_import_adaptive_limit <= 1:
            logger.error(
                "media import stopping after OOM at minimum workers key=%s message=%s",
                failed_key,
                message,
            )
            telemetry.failed_turns += 1
            self._media_current_turn_done += 1
            self._import_stop_requested = True
            self._media_turn_queue = []
            self._media_import_stop_reason = "Недостаточно памяти, импорт остановлен"
            if not self._media_active_turns:
                self._finish_media_import(stopped=True)
            return

        previous_limit = self._media_import_adaptive_limit
        stable_limit = max(1, min(self._media_import_last_stable_worker_limit, previous_limit - 1))
        self._media_import_adaptive_limit = stable_limit
        self._media_import_max_inflight_turns = stable_limit
        self._media_import_last_stable_worker_limit = stable_limit
        telemetry.stable_workers = stable_limit
        telemetry.max_reached_workers = max(
            telemetry.max_reached_workers,
            self._media_import_max_reached_workers,
        )

        inserted_active_keys = {
            key
            for key in self._media_active_turns
            if key in self._inserted_turn_keys
        }
        failed_already_inserted = failed_key in self._inserted_turn_keys
        terminal_count = len(inserted_active_keys) + int(failed_already_inserted)
        if terminal_count:
            self._media_current_turn_done += terminal_count
            telemetry.completed_turns += terminal_count

        requeue_items = [] if failed_already_inserted else [failed_turn_item]
        requeue_items.extend(
            item
            for key, item in sorted(
                self._media_active_turns.items(),
                key=lambda entry: entry[0][1],
            )
            if key not in inserted_active_keys
        )
        self._media_active_turns.clear()
        requeue_items = sorted(
            {
                (item.media_item.job_id or "", item.turn_index): item
                for item in requeue_items
            }.values(),
            key=lambda item: item.turn_index,
        )
        self._media_turn_queue = requeue_items + self._media_turn_queue
        logger.error(
            "media import OOM rollback previous_limit=%s stable_limit=%s requeued=%s message=%s available_memory_mb=%s",
            previous_limit,
            stable_limit,
            len(requeue_items),
            message,
            available_memory_mb(),
        )
        self._set_status(
            f"RAM предел найден: workers {stable_limit}, продолжаю безопасно"
        )
        self._restart_transcription_after_memory_failure()
        self._refresh_transport_state()
        if (
            self._media_current_turn_done >= self._media_current_turn_total
            and not self._media_turn_queue
        ):
            self._complete_current_media_file()
            return
        self._submit_media_turns()

    def _restart_transcription_after_memory_failure(self) -> None:
        try:
            self._stop_worker_service(self.transcription, force=True)
        except Exception:
            logger.exception("failed to stop broken transcription pool")
        self.transcription = self._new_transcription_service(self.model_combo.currentText())
        try:
            self.transcription.start()
        except Exception as exc:
            logger.exception("failed to restart transcription pool after memory failure")
            self._import_stop_requested = True
            self._media_turn_queue = []
            self._media_import_stop_reason = self._memory_failure_message(exc)

    def _update_media_turn_progress(self, turn_item: MediaTurnQueueItem) -> None:
        telemetry = self._media_telemetry_by_job.get(
            turn_item.media_item.job_id or "",
            MediaImportTelemetry(),
        )
        self._update_media_import_progress(
            "транскрибация",
            (
                f"{turn_item.media_item.relative_path.name} · "
                f"готово {self._media_current_turn_done}/{turn_item.total_turns}"
                f" · failed {telemetry.failed_turns}"
                f" · empty {telemetry.empty_turns}"
            ),
        )

    def _complete_current_media_file(self) -> None:
        item = self._media_import_current_item
        if item is None:
            self._submit_next_media_file()
            return
        self._media_import_done_count += 1
        self._media_import_completed_weight += self._media_item_weight(item)
        if self._media_import_single_dialog:
            self._media_import_timeline_offset += self._media_current_duration_seconds
        self._finalize_dialog_speakers(item.dialog_id, item.job_id)
        telemetry = (
            self._media_telemetry_by_job.get(item.job_id)
            if item.job_id is not None
            else None
        )
        if telemetry is not None:
            utterances = self.repository.list_utterances(item.dialog_id)
            remote = [utterance for utterance in utterances if utterance.source == "remote"]
            unknown_count = sum(1 for utterance in remote if utterance.speaker_id is None)
            logger.info(
                "media file completed job_id=%s file=%s planned=%s completed=%s saved=%s failed=%s empty=%s remote=%s unknown=%s",
                item.job_id,
                item.relative_path.as_posix(),
                telemetry.planned_turns,
                telemetry.completed_turns,
                telemetry.saved_turns,
                telemetry.failed_turns,
                telemetry.empty_turns,
                len(remote),
                unknown_count,
            )
            logger.info(
                "media adaptive summary job_id=%s target_workers=%s max_reached=%s stable=%s oom_events=%s",
                item.job_id,
                self._media_import_max_inflight_turns,
                max(telemetry.max_reached_workers, self._media_import_max_reached_workers),
                max(telemetry.stable_workers, self._media_import_last_stable_worker_limit),
                telemetry.oom_events,
            )
        if item.job_id is not None:
            self._finish_processing_job(item.job_id)
        self._cleanup_current_media_audio()
        self._media_turn_queue = []
        self._media_active_turns = {}
        self._media_turn_submission_generation.clear()
        self._cloud_media_turn_keys.clear()
        self._cloud_media_futures.clear()
        self._media_import_current_item = None
        self._media_current_duration_seconds = 0.0
        self._media_current_turn_total = 0
        self._media_current_turn_done = 0
        self._load_dialogs(select_dialog_id=self._active_dialog_id, load_chat=False)
        self._load_speakers()
        self._submit_next_media_file()

    def _finalize_dialog_speakers(
        self,
        dialog_id: int,
        job_id: str | None,
    ) -> None:
        try:
            changed = self.repository.finalize_dialog_speakers(dialog_id)
        except Exception:
            logger.exception(
                "final speaker repair failed dialog_id=%s job_id=%s",
                dialog_id,
                job_id,
            )
            return
        if changed and dialog_id == self._active_dialog_id:
            self._load_dialog_history()

    def _resume_media_import(self) -> None:
        if not self._importing_media:
            return
        self._import_paused = False
        self._media_import_pause_reason = None
        self._set_status("Импорт продолжается")
        self._refresh_transport_state()
        if self._media_turn_queue:
            self._submit_media_turns()
        elif self._media_import_current_item is None:
            self._submit_next_media_file()

    def _request_stop_media_import(self) -> None:
        if not self._importing_media:
            return
        has_active_attributed_file = any(
            item.mode == "attributed_file"
            for item in self._media_active_turns.values()
        )
        active_chunk_job_ids = {
            key[0]
            for key, item in self._media_active_turns.items()
            if item.mode == "attributed_chunks"
        }
        self._import_stop_requested = True
        self._import_paused = False
        self._media_import_pause_reason = None
        self._media_import_stop_reason = None
        self._media_import_queue = []
        self._media_turn_queue = []
        self._set_status("Останавливаю импорт")
        self._refresh_transport_state()
        active_cloud_keys = self._cloud_media_turn_keys.intersection(
            self._media_active_turns
        )
        if active_cloud_keys:
            pending_cloud_futures = [
                self._cloud_media_futures.get(key) for key in active_cloud_keys
            ]
            self._finish_media_import(stopped=True)
            for future in pending_cloud_futures:
                if future is not None:
                    future.cancel()
            return
        if active_chunk_job_ids:
            cancel = getattr(self.transcription, "cancel_attributed_chunks", None)
            requested = bool(
                callable(cancel)
                and any(bool(cancel(job_id)) for job_id in active_chunk_job_ids)
            )
            if requested:
                self._set_status("Останавливаю после текущего блока")
                return
        if has_active_attributed_file or active_chunk_job_ids:
            self._finish_media_import(stopped=True)
            return
        if not self._media_active_turns:
            self._finish_media_import(stopped=True)

    def _finish_media_import(self, stopped: bool = False) -> None:
        warnings = list(self._media_import_warnings)
        stop_reason = self._media_import_stop_reason
        self._stop_worker_service(self.media_import, force=True)
        self.media_import = self._new_media_import_service(self.model_combo.currentText())
        if self._importing_media and not self._listening:
            self._stop_worker_service(self.transcription, force=True)
            self.transcription = self._new_transcription_service(
                self.transcription_settings.live_model_size,
                live_mode=True,
            )
            self._preloaded_model_keys.clear()
        self._cleanup_current_media_audio()
        self._clear_processing_jobs(kind="media_import")
        self._media_import_queue = []
        self._media_turn_queue = []
        self._media_active_turns = {}
        self._media_turn_submission_generation.clear()
        self._cloud_media_turn_keys.clear()
        self._cloud_media_futures.clear()
        self._importing_media = False
        self._cloud_operation_active = False
        self._import_paused = False
        self._import_stop_requested = False
        self._media_import_pause_reason = None
        self._media_import_stop_reason = None
        self._media_import_total = 0
        self._media_import_done_count = 0
        self._media_import_single_dialog = False
        self._media_import_timeline_offset = 0.0
        self._media_import_current_item = None
        self._media_current_duration_seconds = 0.0
        self._media_current_turn_total = 0
        self._media_current_turn_done = 0
        self._media_import_completed_weight = 0.0
        self._media_import_total_weight = 0.0
        self._media_import_item_by_job.clear()
        self._media_telemetry_by_job.clear()
        self._media_import_warmed_turn_slots = 0
        self._media_import_adaptive_limit = 1
        self._media_import_last_stable_worker_limit = 1
        self._media_import_max_reached_workers = 1
        self._media_import_oom_events = 0
        self._media_import_memory_warning_shown = False
        self._refresh_transport_state()
        self._load_dialogs(select_dialog_id=self._active_dialog_id, load_chat=False)
        self._load_speakers()
        status = (
            stop_reason
            if stopped and stop_reason
            else ("Импорт остановлен" if stopped else "Импорт завершен")
        )
        progress_text = (
            stop_reason
            if stopped and stop_reason
            else (
                "Распознавание: остановлено"
                if stopped
                else "Распознавание: завершено"
            )
        )
        self._set_status(status)
        self.media_import_progress.setValue(
            100 if not stopped else self.media_import_progress.value()
        )
        self.media_import_progress.setFormat(self._t(progress_text))
        self.media_import_progress.hide()
        if warnings and not stopped:
            shown = "\n".join(warnings[:8])
            extra = "" if len(warnings) <= 8 else f"\n...и еще {len(warnings) - 8}"
            self._show_warning(f"Импорт завершен с предупреждениями:\n{shown}{extra}")

    def _cleanup_current_media_audio(self) -> None:
        path = self._media_current_temp_audio_path
        self._media_current_temp_audio_path = None
        self._remove_temporary_audio_path(str(path) if path is not None else None)

    @staticmethod
    def _remove_temporary_audio_path(path: str | None) -> None:
        if not path:
            return
        try:
            Path(path).unlink(missing_ok=True)
        except OSError:
            logger.exception("failed to remove temporary media audio path=%s", path)

    def _update_media_import_progress(
        self, stage: str, current_name: str | None = None
    ) -> None:
        if self._media_import_total <= 0:
            self.media_import_progress.setValue(0)
            self.media_import_progress.setFormat(self._t("Распознавание: idle"))
            return
        progress = round(
            (self._media_import_done_count / self._media_import_total) * 100
        )
        progress = max(0, min(99, progress))
        current_index = min(self._media_import_done_count + 1, self._media_import_total)
        name = f" · {current_name}" if current_name else ""
        self.media_import_progress.setValue(progress)
        self.media_import_progress.setFormat(
            self._t(f"{stage} · {current_index}/{self._media_import_total}{name}")
        )

    def _prepare_media_import_items(
        self, items: list[MediaImportQueueItem]
    ) -> list[MediaImportQueueItem]:
        prepared: list[MediaImportQueueItem] = []
        for item in items:
            duration = item.duration_seconds
            if duration is None:
                try:
                    duration = probe_media_duration_seconds(item.media_path)
                except Exception:
                    duration = None
            prepared.append(replace(item, duration_seconds=duration))
        return prepared

    @staticmethod
    def _media_item_weight(item: MediaImportQueueItem) -> float:
        return max(1.0, float(item.duration_seconds or 0.0))

    def _ensure_model_loaded_then(
        self,
        operation_label: str,
        after_load: Callable[[], None],
        *,
        model_size: str | None = None,
        live_mode: bool = False,
    ) -> None:
        if self._cloud_processing_active():
            after_load()
            return
        model = model_size or self.model_combo.currentText()
        runtime = self._runtime_for_model(model)
        key = self._model_key(model, runtime)
        if self._local_model_is_ready(model, runtime, live_mode=live_mode):
            after_load()
            return
        if not self._confirm_model_load(
            model,
            runtime,
            operation_label,
            live_mode=live_mode,
        ):
            return
        self._pending_after_model_load = after_load
        self._begin_model_load(model, runtime, key, live_mode=live_mode)

    def _local_model_is_ready(
        self,
        model: str,
        runtime: WhisperRuntime,
        *,
        live_mode: bool,
    ) -> bool:
        key = self._model_key(model, runtime)
        return bool(
            key in self._preloaded_model_keys
            and getattr(self.transcription, "model_size", None) == model
            and bool(getattr(self.transcription, "live_mode", False)) == live_mode
        )

    def _confirm_model_load(
        self,
        model: str,
        runtime: WhisperRuntime,
        operation_label: str,
        *,
        live_mode: bool = False,
    ) -> bool:
        download_mb = transcription_model_download_mb(model)
        memory_mb = transcription_model_memory_mb(model)
        workers = 1 if live_mode else self._effective_worker_count(model, runtime)
        is_parakeet = (
            transcription_model_spec(model).backend
            == TRANSCRIPTION_BACKEND_NEMO_SPEECH
        )
        if is_parakeet:
            cached = bool(verify_parakeet_install().get("ready"))
        else:
            cached = whisper_model_is_cached(model)
        if is_parakeet and cached:
            return self._confirm(
                f"Для {operation_label} установка Parakeet и NeMo-Speech готова.\n\n"
                "Скачивание не потребуется; перед запуском будет повторно "
                "проверена целостность runtime и модели.\n"
                "Parakeet загружается один раз на каждое задание распознавания.\n"
                f"Примерное потребление памяти: {self._format_size_mb(memory_mb)}.\n"
                f"Backend: {runtime.label}.\n\n"
                "Во время проверки Start и импорт недоступны."
            )
        if is_parakeet:
            return self._confirm(
                f"Для {operation_label} нужно установить NeMo-Speech и скачать "
                "Parakeet TDT v3 Q8.\n\n"
                f"Примерный размер скачивания: {self._format_size_mb(download_mb)}.\n"
                f"Примерное потребление памяти: {self._format_size_mb(memory_mb)}.\n"
                f"Backend: {runtime.label}.\n"
                "Модель будет загружаться один раз на каждое задание распознавания.\n\n"
                "Во время установки можно читать чаты, искать и экспортировать; "
                "Start и импорт временно недоступны."
            )
        if cached:
            message = (
                f"Для {operation_label} модель «{model}» уже найдена в локальном кэше.\n\n"
                "Скачивание не потребуется, но модель нужно загрузить в память.\n"
                f"Примерное потребление памяти на worker: {self._format_size_mb(memory_mb)}.\n"
                f"Backend: {runtime.label}.\n"
                f"Целевой максимум процессов: {workers}.\n\n"
                "Во время загрузки модели в память Start и импорт недоступны."
            )
        else:
            message = (
                f"Для {operation_label} нужно скачать и загрузить модель «{model}».\n\n"
                f"Примерный размер скачивания: {self._format_size_mb(download_mb)}.\n"
                f"Примерное потребление памяти на worker: {self._format_size_mb(memory_mb)}.\n"
                f"Backend: {runtime.label}.\n"
                f"Целевой максимум процессов: {workers}.\n\n"
                "Во время скачивания можно читать чаты, искать и экспортировать; "
                "Start и импорт временно недоступны."
            )
        return self._confirm(message)

    def _summary_hf_download_needed(self, model_name: str) -> bool:
        if self._effective_summary_backend() != SUMMARY_BACKEND_BUILTIN_GGUF:
            return False
        if self.summary_settings.local_gguf_path:
            return False
        spec = summary_model_by_name(model_name)
        try:
            checker = BuiltinGgufSummaryService(
                device_mode=self.summary_settings.device_mode,
                device_index=self.summary_settings.device_index,
            )
            return checker._find_local_model(spec) is None  # type: ignore[attr-defined]
        except Exception:
            return True

    def _summary_worker_is_reusable(self, spec: SummaryModelSpec) -> bool:
        if self._effective_summary_backend() != SUMMARY_BACKEND_BUILTIN_GGUF:
            return False
        checker = getattr(
            self.summary_service.backend,
            "has_compatible_worker",
            None,
        )
        if not callable(checker):
            return False
        try:
            return bool(
                checker(
                    spec.name,
                    self.summary_settings.context_tokens,
                    self.summary_settings.local_gguf_path,
                )
            )
        except Exception:
            logger.exception("failed to inspect resident summary worker")
            return False

    def _confirm_summary_model_load(self, model_name: str) -> bool:
        spec = summary_model_by_name(model_name)
        estimate = estimate_summary_hardware(
            spec.name,
            self.summary_settings.device_mode,
            self.summary_settings.device_index,
            stt_runtime_label=self._whisper_runtime.label,
            context_tokens=self.summary_settings.context_tokens,
            model_path=self.summary_settings.local_gguf_path,
        )
        if getattr(estimate, "blocked", False):
            self._show_warning(
                "Локальную AI-модель нельзя безопасно загрузить.\n\n"
                f"{estimate.warning or 'Недостаточно свободной RAM/VRAM.'}\n\n"
                "Уменьшите контекст, выберите меньшую модель или освободите память."
            )
            return False
        backend_label = self._summary_backend_label(self._effective_summary_backend())
        warning = f"\n\n{estimate.warning}" if estimate.warning else ""
        hf_warning = ""
        if self._summary_hf_download_needed(spec.name):
            fallback_hint = "Также можно скачать `.gguf` самостоятельно и выбрать его в настройках."
            if ollama_is_available():
                fallback_hint = (
                    "Можно скачать `.gguf` самостоятельно и выбрать его в настройках, "
                    "либо использовать кнопку `Скачать через Ollama`."
                )
            hf_warning = (
                "\n\nЗагрузка возобновляется после обрыва и автоматически переключается "
                f"с Xet на HTTP Range при зависании. {fallback_hint}"
            )
        return self._confirm(
            f"Будет загружена AI-модель «{spec.label}» ({spec.parameters}).\n\n"
            f"Backend: {backend_label}.\n"
            f"Контекст: {estimate.context_tokens} токенов.\n"
            f"Оценка памяти: модель "
            f"{self._format_size_mb(estimate.model_memory_mb)} + KV-кэш "
            f"{self._format_size_mb(estimate.kv_cache_memory_mb)} + runtime "
            f"{self._format_size_mb(estimate.runtime_memory_mb)} = пик "
            f"{self._format_size_mb(estimate.peak_memory_mb)}; с запасом "
            f"{self._format_size_mb(estimate.required_available_mb)}.\n"
            "Во время загрузки можно читать чаты, искать и экспортировать."
            f"{warning}{hf_warning}\n\n"
            "Скачать сейчас?"
        )

    def _begin_summary_model_pull(
        self,
        model_name: str,
        force_ollama_cli: bool = False,
    ) -> None:
        if self._is_busy():
            return
        spec = summary_model_by_name(model_name)
        job_id = uuid.uuid4().hex
        self._summary_model_job_id = job_id
        self._summary_model_loading = True
        self._summary_started_at = time.monotonic()
        self.summary_progress.setRange(0, 0)
        self.summary_progress.setFormat(self._t(f"AI-модель: {spec.label}"))
        mode = "через Ollama" if force_ollama_cli else ""
        self._set_status(f"Скачивание AI-модели {mode}: {spec.label}".strip())
        self._refresh_transport_state()
        summary_service = self.summary_service
        pull_service: object
        if force_ollama_cli:
            pull_service = OllamaService()
        else:
            pull_service = summary_service.backend
        self._summary_model_job_service = pull_service
        if not force_ollama_cli:
            summary_service.begin_job()

        def pull_model() -> str:
            if force_ollama_cli:
                pull_service.pull_model_cli(  # type: ignore[attr-defined]
                    summary_model_ollama_tag(spec.name),
                    progress=self.signals.summary_progress.emit,
                )
            else:
                summary_service.ensure_model(
                    spec.name,
                    progress=self.signals.summary_progress.emit,
                )
            return spec.label

        future = self._summary_executor.submit(pull_model)
        self._summary_model_future = future
        future.add_done_callback(
            lambda done, job_id=job_id: self._on_summary_model_future_done(
                done,
                job_id,
            )
        )

    def _on_summary_model_future_done(
        self,
        future: concurrent.futures.Future[str],
        job_id: str,
    ) -> None:
        if (
            not self._summary_model_loading
            or job_id != self._summary_model_job_id
        ):
            return
        try:
            label = future.result()
        except Exception as exc:
            logger.exception("summary model pull failed")
            self.signals.summary_model_failed.emit(str(exc))
            return
        self.signals.summary_model_ready.emit(label)

    @Slot(str)
    def _on_summary_model_ready(self, label: str) -> None:
        self._finish_summary_ui(done=True)
        self._set_status(f"AI-модель готова: {label}")

    @Slot(str)
    def _on_summary_model_failed(self, message: str) -> None:
        self._finish_summary_ui()
        self._set_status("Ошибка загрузки AI-модели")
        self._show_warning(f"Не удалось загрузить AI-модель:\n{message}")

    def _request_stop_summary_model_download(self) -> None:
        if not self._summary_model_loading:
            return
        try:
            old_summary_service = self.summary_service
            job_service = self._summary_model_job_service
            cancel = getattr(job_service, "cancel_download", None)
            if callable(cancel):
                cancel()
            close = getattr(job_service, "close", None)
            if callable(close):
                close()
            if job_service is not old_summary_service.backend:
                close_backend = getattr(old_summary_service.backend, "close", None)
                if callable(close_backend):
                    close_backend()
        except Exception:
            logger.exception("failed to cancel summary model download")
        if self._summary_model_future is not None:
            self._summary_model_future.cancel()
        try:
            self._summary_executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            logger.exception("failed to shutdown summary download executor")
        self._summary_executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        self.summary_service = DialogSummaryService(self._new_summary_backend())
        self._finish_summary_ui()
        self._set_status("Загрузка AI-модели остановлена; прогресс сохранён")

    def _begin_model_load(
        self,
        model: str,
        runtime: WhisperRuntime,
        key: tuple[str, str, str, int],
        *,
        live_mode: bool = False,
    ) -> None:
        self._model_load_generation += 1
        self._model_load_active_generation = self._model_load_generation
        self._model_loading = True
        self._model_load_key = key
        self._model_load_started_at = time.monotonic()
        self._model_load_model = model
        self._model_load_is_live = live_mode
        self._model_load_runtime_label = runtime.label
        self._model_load_stage = "checking"
        self._model_load_downloaded_bytes = None
        self._model_load_total_bytes = None
        self._model_load_detail = ""
        self.processing_progress.setRange(0, 0)
        self.processing_progress.setFormat(
            self._t(f"Скачивание/загрузка модели: {model} · {runtime.label}")
        )
        self.processing_detail_label.show()
        self._refresh_model_load_status()
        self.model_load_timer.start()
        self._refresh_transport_state()
        try:
            self._stop_worker_service(self.transcription, force=True)
            self._preloaded_model_keys.clear()
            if (
                transcription_model_spec(model).backend
                == TRANSCRIPTION_BACKEND_NEMO_SPEECH
            ):
                self._begin_parakeet_install(model, runtime, key)
                return
            cached_path = whisper_model_cached_path(model)
            if cached_path is not None:
                self._handle_model_load_progress(
                    ModelLoadProgress(
                        model_size=model,
                        stage="cached",
                        downloaded_bytes=None,
                        total_bytes=None,
                        detail="Модель найдена в локальном кэше",
                        updated_at=time.time(),
                    )
                )
                self._start_model_preload(model, runtime, key, cached_path)
                return
            request_value = whisper_model_download_request(
                model,
                route_policy=self.model_download_settings.route_mode,
                download_profile=self.model_download_settings.profile,
                job_id=self._new_job_id("model-download"),
            )
            self._pending_stt_download = (model, runtime, key)
            self._active_model_download_job_id = request_value.job_id
            self.model_download_service.start(request_value)
        except Exception as exc:
            logger.exception("failed to start model download/preload")
            self._finish_model_load_failed(str(exc))

    def _begin_parakeet_install(
        self,
        model: str,
        runtime: WhisperRuntime,
        key: tuple[str, str, str, int],
    ) -> None:
        generation = self._model_load_active_generation
        cancel_event = threading.Event()
        self._model_install_cancel_event = cancel_event
        self._model_load_stage = "checking"
        self._model_load_detail = "Проверка кэша"
        self._refresh_model_load_status()

        def report(event: ModelDownloadProgress) -> None:
            self.signals.model_load_progress.emit(
                ModelLoadProgress(
                    model_size=model,
                    stage=event.stage,
                    downloaded_bytes=event.downloaded_bytes,
                    total_bytes=event.total_bytes,
                    detail=event.detail,
                    updated_at=event.updated_at,
                    speed_bps=event.speed_bps,
                    eta_seconds=event.eta_seconds,
                    route=event.route,
                    engine=event.engine,
                    retry_count=event.retry_count,
                    resumed_bytes=event.resumed_bytes,
                )
            )

        def install() -> ParakeetRuntime:
            try:
                return resolve_parakeet_runtime()
            except ParakeetRuntimeUnavailable:
                return install_parakeet_runtime(
                    progress=report,
                    cancel_event=cancel_event,
                )

        future = self._model_install_executor.submit(install)
        self._model_install_future = future
        future.add_done_callback(
            lambda done: self._on_parakeet_install_future_done(
                done,
                model,
                runtime,
                key,
                cancel_event,
                generation,
            )
        )

    def _on_parakeet_install_future_done(
        self,
        future: concurrent.futures.Future[ParakeetRuntime],
        model: str,
        runtime: WhisperRuntime,
        key: tuple[str, str, str, int],
        cancel_event: threading.Event,
        generation: int | None,
    ) -> None:
        if cancel_event.is_set():
            return
        try:
            installed = future.result()
        except concurrent.futures.CancelledError:
            return
        except Exception as exc:
            logger.exception("Parakeet install failed")
            try:
                self.signals.model_load_failed.emit((generation, key, str(exc)))
            except RuntimeError:
                pass
            return
        try:
            self.signals.parakeet_install_ready.emit(
                (generation, model, runtime, key, str(installed.model_path))
            )
        except RuntimeError:
            pass

    @Slot(object)
    def _on_parakeet_install_ready(self, payload) -> None:  # type: ignore[no-untyped-def]
        if getattr(self, "_closing", False) or not self._model_loading:
            return
        if isinstance(payload, tuple) and len(payload) == 5:
            generation, model, runtime, key, model_path = payload
        else:
            model, runtime, key, model_path = payload
            generation = self._model_load_active_generation
        if (
            generation != self._model_load_active_generation
            or key != self._model_load_key
            or model != self._model_load_model
        ):
            return
        self._model_install_future = None
        self._model_install_cancel_event = None
        self._start_model_preload(model, runtime, key, model_path)

    def _start_model_preload(
        self,
        model: str,
        runtime: WhisperRuntime,
        key: tuple[str, str, str, int],
        model_path: str,
    ) -> None:
        generation = self._model_load_active_generation
        self._whisper_model_path = model_path
        self._whisper_model_path_model = model
        is_parakeet = (
            transcription_model_spec(model).backend
            == TRANSCRIPTION_BACKEND_NEMO_SPEECH
        )
        if is_parakeet:
            self._model_load_stage = "checking"
            self._model_load_detail = (
                "Проверяю целостность NeMo-Speech и Parakeet. "
                "Модель будет загружаться один раз на задание распознавания."
            )
        else:
            self._model_load_stage = "loading"
            self._model_load_detail = (
                "Модель скачана, выбранный STT backend загружает её в память."
            )
        self._refresh_model_load_status()
        try:
            self.transcription = self._new_transcription_service(
                model,
                model_path=model_path,
                live_mode=self._model_load_is_live,
            )
            future = self.transcription.submit_model_preload(model_path)
            self._model_preload_future = future
        except Exception as exc:
            logger.exception("failed to submit model preload")
            self._finish_model_load_failed(str(exc))
            return
        future.add_done_callback(
            lambda done, expected_key=key, expected_generation=generation: self._on_model_load_future_done(
                done,
                expected_key,
                expected_generation,
            )
        )

    @Slot()
    def _refresh_model_load_status(self) -> None:
        if not self._model_loading or self._model_load_started_at is None:
            return
        elapsed_seconds = max(0, int(time.monotonic() - self._model_load_started_at))
        elapsed = self._format_elapsed(elapsed_seconds)
        model = self._model_load_model or self.model_combo.currentText()
        runtime_label = self._model_load_runtime_label or self._whisper_runtime.label
        stage_label = self._t(self._model_load_stage_label(self._model_load_stage))
        self._set_status(f"{stage_label} {model} · {elapsed}")
        self.setWindowTitle(f"{APP_NAME} · {stage_label.lower()} {model} · {elapsed}")
        if self._model_load_stage not in {"downloading", "downloaded", "cached"}:
            self.processing_progress.setRange(0, 0)
            self.processing_progress.setFormat(
                self._t(f"{stage_label}: {model} · {elapsed}")
            )
        if (
            transcription_model_spec(model).backend
            == TRANSCRIPTION_BACKEND_NEMO_SPEECH
        ):
            default_detail = (
                "Проверяю установку NeMo-Speech и Parakeet. "
                "После проверки модель будет загружаться один раз "
                "на задание распознавания."
            )
        else:
            default_detail = (
                f"Модель {model} готовится для {runtime_label}. "
                "Если её нет в локальном кэше, сейчас идёт скачивание; "
                "после скачивания выбранный STT backend загрузит модель в память."
            )
        detail = self._model_load_detail or default_detail
        if elapsed_seconds >= 180:
            detail += (
                " Загрузка дольше 3 минут возможна для крупных моделей, "
                "первой установки Parakeet или на медленной сети."
            )
        if elapsed_seconds >= 600:
            detail += (
                " Уже больше 10 минут: проверьте терминал на ошибки HuggingFace/сети "
                "или свободную память."
            )
        self.processing_detail_label.setText(self._t(detail))

    def _handle_model_load_progress(self, event: ModelLoadProgress) -> None:
        if not self._model_loading:
            return
        self._model_load_stage = event.stage
        self._model_load_model = event.model_size
        self._model_load_downloaded_bytes = event.downloaded_bytes
        self._model_load_total_bytes = event.total_bytes
        stage_label = self._t(self._model_load_stage_label(event.stage))
        if event.stage == "downloading" and event.total_bytes:
            percent = event.percent or 0
            self.processing_progress.setRange(0, 100)
            self.processing_progress.setValue(percent)
            self.processing_progress.setFormat(
                self._t(f"Скачивание {event.model_size}: {percent}%")
            )
            detail_parts = [
                f"{self._format_bytes(event.downloaded_bytes or 0)} / "
                f"{self._format_bytes(event.total_bytes)}",
            ]
            if event.engine:
                detail_parts.append(event.engine.upper())
            if event.route:
                detail_parts.append(event.route)
            if event.speed_bps:
                detail_parts.append(f"{self._format_bytes(int(event.speed_bps))}/s")
            if event.eta_seconds is not None:
                detail_parts.append(
                    f"осталось ~{self._format_elapsed(round(event.eta_seconds))}"
                )
            if event.retry_count:
                detail_parts.append(f"повторы: {event.retry_count}")
            if event.resumed_bytes:
                detail_parts.append(
                    f"продолжено с {self._format_bytes(event.resumed_bytes)}"
                )
            if event.detail:
                detail_parts.append(event.detail)
            self._model_load_detail = " · ".join(detail_parts)
        elif event.stage in {"downloaded", "cached"}:
            self.processing_progress.setRange(0, 100)
            self.processing_progress.setValue(100)
            self.processing_progress.setFormat(
                self._t(f"{stage_label}: {event.model_size}")
            )
            if event.total_bytes:
                if (
                    transcription_model_spec(event.model_size).backend
                    == TRANSCRIPTION_BACKEND_NEMO_SPEECH
                ):
                    self._model_load_detail = (
                        f"{self._format_bytes(event.total_bytes)} готово. "
                        "Теперь проверяется целостность модели и runtime."
                    )
                else:
                    self._model_load_detail = (
                        f"{self._format_bytes(event.total_bytes)} готово. "
                        "Теперь модель загружается в память."
                    )
            else:
                self._model_load_detail = (
                    event.detail or "Модель уже есть в локальном кэше."
                )
        elif event.stage == "loading":
            self.processing_progress.setRange(0, 0)
            self.processing_progress.setFormat(
                self._t(f"Загрузка в память: {event.model_size}")
            )
            self._model_load_detail = (
                event.detail
                or "Модель скачана, выбранный STT backend загружает её в память."
            )
        else:
            self.processing_progress.setRange(0, 0)
            self.processing_progress.setFormat(
                self._t(f"{stage_label}: {event.model_size}")
            )
            details = [event.detail] if event.detail else []
            if event.engine:
                details.append(event.engine.upper())
            if event.route:
                details.append(event.route)
            if event.retry_count:
                details.append(f"повторы: {event.retry_count}")
            self._model_load_detail = " · ".join(details)
        self._refresh_model_load_status()

    @staticmethod
    def _model_load_stage_label(stage: str) -> str:
        labels = {
            "checking": "Проверка кэша",
            "fallback": "Переход на HTTP",
            "downloading": "Скачивание",
            "downloaded": "Скачано",
            "cached": "В кэше",
            "loading": "Загрузка в память",
            "done": "Готово",
            "failed": "Ошибка",
        }
        return labels.get(stage or "", "Скачивание/загрузка")

    def _on_model_load_future_done(
        self,
        future: concurrent.futures.Future[WhisperRuntime],
        expected_key: tuple[str, str, str, int],
        expected_generation: int | None = None,
    ) -> None:
        try:
            runtime = future.result()
        except concurrent.futures.CancelledError:
            return
        except Exception as exc:
            logger.exception("model preload failed key=%s", expected_key)
            try:
                self.signals.model_load_failed.emit(
                    (expected_generation, expected_key, str(exc))
                )
            except RuntimeError:
                pass
            return
        try:
            self.signals.model_load_ready.emit(
                (expected_generation, expected_key, runtime)
            )
        except RuntimeError:
            pass

    @Slot(object)
    def _on_model_load_ready(self, payload) -> None:  # type: ignore[no-untyped-def]
        if getattr(self, "_closing", False) or not self._model_loading:
            return
        if isinstance(payload, tuple) and len(payload) == 3:
            generation, expected_key, runtime = payload
        else:
            expected_key, runtime = payload
            generation = self._model_load_active_generation
        if (
            generation != self._model_load_active_generation
            or expected_key != self._model_load_key
        ):
            logger.info(
                "ignoring stale model preload ready generation=%s key=%s "
                "active_generation=%s active_key=%s",
                generation,
                expected_key,
                self._model_load_active_generation,
                self._model_load_key,
            )
            return
        self._model_preload_future = None
        model = self._model_load_model or self.model_combo.currentText()
        current_runtime = self._runtime_for_model(model)
        current_key = self._model_key(model, current_runtime)
        if self._model_key(model, runtime) == current_key:
            runtime = current_runtime
        self._whisper_runtime = runtime
        self._whisper_runtime_model = model
        runtime_cache = getattr(self, "_whisper_runtime_by_model", None)
        if runtime_cache is None:
            runtime_cache = {}
            self._whisper_runtime_by_model = runtime_cache
        runtime_cache[model] = runtime
        self.runtime_label.setText(runtime.label)
        self.runtime_label.setToolTip(runtime.reason)
        self.transcription.device = runtime.device
        self.transcription.compute_type = runtime.compute_type
        self.transcription.device_index = runtime.device_index
        self.transcription.runtime = runtime
        if model == self.transcription_settings.model_size:
            self.media_import.device = runtime.device
            self.media_import.compute_type = runtime.compute_type
            self.media_import.device_index = runtime.device_index
            self.media_import.runtime = runtime
        loaded_key = self._model_key(model, runtime)
        self._preloaded_model_keys.add(loaded_key)
        if loaded_key != expected_key:
            logger.info(
                "model preload completed with runtime fallback expected=%s loaded=%s",
                expected_key,
                loaded_key,
            )
        self._refresh_settings_summary()
        self._finish_model_load_ui()
        action = self._pending_after_model_load
        self._pending_after_model_load = None
        pending_summary_model = self._pending_summary_model_pull
        self._pending_summary_model_pull = None
        if action is None:
            self._set_status(f"Модель {model} готова")
            if pending_summary_model:
                QTimer.singleShot(
                    0,
                    lambda model_name=pending_summary_model: self._begin_summary_model_pull(
                        model_name
                    ),
                )
            return
        if action is not None:
            try:
                action()
            except Exception as exc:
                logger.exception("post model-load action failed")
                self._show_warning(str(exc))

    @Slot(object)
    def _on_model_load_failed(self, payload: object) -> None:
        if getattr(self, "_closing", False):
            return
        if isinstance(payload, tuple) and len(payload) == 3:
            generation, expected_key, message = payload
            if (
                not self._model_loading
                or generation != self._model_load_active_generation
                or expected_key != self._model_load_key
            ):
                logger.info(
                    "ignoring stale model preload failure generation=%s key=%s",
                    generation,
                    expected_key,
                )
                return
        else:
            message = payload
            if not self._model_loading:
                return
        self._finish_model_load_failed(str(message))

    def _finish_model_load_failed(self, message: str) -> None:
        if not self._model_loading:
            logger.info("ignoring model load failure without an active load: %s", message)
            return
        failed_live_mode = self._model_load_is_live
        self._invalidate_model_load_callbacks()
        self._finish_model_load_ui()
        self._pending_after_model_load = None
        self._pending_summary_model_pull = None
        self._recreate_transcription_after_model_load_failure(
            live_mode=failed_live_mode
        )
        self._set_status("Ошибка загрузки модели")
        self._show_warning(f"Не удалось загрузить модель:\n{message}")
        self._reject_pending_model_load(message)

    def _invalidate_model_load_callbacks(self) -> None:
        self._model_load_generation += 1
        self._model_load_active_generation = None
        self._model_preload_future = None

    def _recreate_transcription_after_model_load_failure(
        self,
        *,
        live_mode: bool,
    ) -> None:
        try:
            self._stop_worker_service(self.transcription, force=True)
        except Exception:
            logger.exception("failed to stop transcription after model load failure")
        fallback_model = (
            self.transcription_settings.live_model_size
            if live_mode
            else self.transcription_settings.model_size
        )
        try:
            self.transcription = self._new_transcription_service(
                fallback_model,
                live_mode=live_mode,
            )
        except Exception:
            # Rejecting fallback waiters is more important than constructing a
            # replacement service here. The next explicit Start recreates or
            # retries the service through the normal model-load path.
            logger.exception(
                "failed to recreate transcription after model load failure"
            )

    def _finish_model_load_ui(self) -> None:
        self.model_load_timer.stop()
        self._model_loading = False
        self._model_install_future = None
        self._model_install_cancel_event = None
        self._active_model_download_job_id = None
        self._pending_stt_download = None
        self._model_load_key = None
        self._model_preload_future = None
        self._model_load_started_at = None
        self._model_load_model = ""
        self._model_load_is_live = False
        self._model_load_runtime_label = ""
        self._model_load_stage = ""
        self._model_load_downloaded_bytes = None
        self._model_load_total_bytes = None
        self._model_load_detail = ""
        self.setWindowTitle(APP_NAME)
        self.processing_progress.setRange(0, 100)
        self.processing_progress.setValue(0)
        self.processing_progress.setFormat(self._t("Обработка: idle"))
        self.processing_detail_label.clear()
        self.processing_detail_label.hide()
        self._refresh_transport_state()

    @staticmethod
    def _model_key(
        model: str,
        runtime: WhisperRuntime,
    ) -> tuple[str, str, str, int]:
        return (model, runtime.device, runtime.compute_type, runtime.device_index)

    @staticmethod
    def _format_size_mb(value_mb: int) -> str:
        if value_mb >= 1024:
            return f"{value_mb / 1024:.1f} GB"
        return f"{value_mb} MB"

    @staticmethod
    def _format_bytes(value: int) -> str:
        if value >= 1024 * 1024 * 1024:
            return f"{value / (1024 * 1024 * 1024):.2f} GB"
        if value >= 1024 * 1024:
            return f"{value / (1024 * 1024):.1f} MB"
        if value >= 1024:
            return f"{value / 1024:.1f} KB"
        return f"{value} B"

    @staticmethod
    def _format_elapsed(seconds: int) -> str:
        minutes, remaining = divmod(max(0, seconds), 60)
        hours, minutes = divmod(minutes, 60)
        if hours:
            return f"{hours:d}:{minutes:02d}:{remaining:02d}"
        return f"{minutes:02d}:{remaining:02d}"

    def _runtime_for_model(self, model_size: str | None = None) -> WhisperRuntime:
        model = model_size or self.model_combo.currentText()
        runtime_cache = getattr(self, "_whisper_runtime_by_model", None)
        if runtime_cache is None:
            runtime_cache = {}
            self._whisper_runtime_by_model = runtime_cache
        runtime = runtime_cache.get(model)
        if runtime is None:
            runtime = self._resolve_runtime_for_settings(model)
            runtime_cache[model] = runtime
            logger.info(
                "whisper runtime resolved model=%s runtime=%s reason=%s",
                model,
                runtime.label,
                runtime.reason,
            )
        return runtime

    def _refresh_whisper_runtime(self, model_size: str | None = None) -> None:
        model = model_size or self.model_combo.currentText()
        self._whisper_runtime = self._resolve_runtime_for_settings(model)
        self._whisper_runtime_model = model
        runtime_cache = getattr(self, "_whisper_runtime_by_model", None)
        if runtime_cache is None:
            runtime_cache = {}
            self._whisper_runtime_by_model = runtime_cache
        runtime_cache[model] = self._whisper_runtime
        if hasattr(self, "runtime_label"):
            self.runtime_label.setText(self._whisper_runtime.label)
            self.runtime_label.setToolTip(self._whisper_runtime.reason)
        if hasattr(self, "settings_summary_label"):
            self._refresh_settings_summary()
        logger.info(
            "whisper runtime selected model=%s runtime=%s reason=%s",
            model,
            self._whisper_runtime.label,
            self._whisper_runtime.reason,
        )

    def _resolve_runtime_for_settings(self, model_size: str) -> WhisperRuntime:
        if (
            transcription_model_spec(model_size).backend
            == TRANSCRIPTION_BACKEND_NEMO_SPEECH
        ):
            return parakeet_runtime_descriptor()
        settings = getattr(self, "transcription_settings", TranscriptionSettings())
        return resolve_whisper_runtime(
            model_size,
            settings.device_mode,
            settings.device_index,
        )

    def _refresh_media_import_worker_limit(self, model_size: str | None = None) -> None:
        model = model_size or self.model_combo.currentText()
        runtime = self._runtime_for_model(model)
        self._media_import_max_inflight_turns = self._transcription_worker_count(
            model,
            runtime,
            self.transcription_settings.worker_limit,
        )

    def _reset_media_adaptive_workers(self) -> None:
        self._media_import_adaptive_limit = 1
        self._media_import_last_stable_worker_limit = self._media_import_adaptive_limit
        self._media_import_max_reached_workers = self._media_import_adaptive_limit
        self._media_import_oom_events = 0
        self._media_import_memory_warning_shown = False

    def _media_submit_memory_block_reason(self, next_active_count: int) -> str | None:
        if unsafe_transcription_workers_allowed():
            return None
        if next_active_count <= self._media_import_warmed_turn_slots:
            return None
        model_size = self.model_combo.currentText()
        runtime = self._runtime_for_model(model_size)
        available = available_memory_mb()
        if available is None:
            return None
        required = transcription_submit_memory_required_mb(model_size, runtime)
        if available >= required:
            return None
        return (
            "RAM guard предупреждает: "
            f"{model_size} требует примерно {required} MB свободной RAM, "
            f"доступно {available} MB."
        )

    @staticmethod
    def _is_memory_pool_failure(exc: BaseException) -> bool:
        if isinstance(exc, BrokenProcessPool):
            return True
        message = str(exc).lower()
        return (
            "brokenprocesspool" in message
            or ("process pool" in message and "terminated" in message)
            or "killed" in message
            or "out of memory" in message
            or "cannot allocate memory" in message
        )

    @staticmethod
    def _memory_failure_message(exc: BaseException) -> str:
        return (
            "Недостаточно памяти для распознавания выбранной моделью. "
            "Уже сохранённые фразы останутся в диалоге. "
            f"Подробности: {exc}"
        )

    def _new_job_id(self, prefix: str) -> str:
        return f"{prefix}-{uuid.uuid4().hex}"

    def _remember_terminal_processing_job(self, job_id: str) -> None:
        if not job_id or job_id in self._terminal_processing_job_ids:
            return
        self._terminal_processing_job_ids.add(job_id)
        self._terminal_processing_job_order.append(job_id)
        while len(self._terminal_processing_job_order) > TERMINAL_PROCESSING_JOB_HISTORY:
            expired = self._terminal_processing_job_order.popleft()
            self._terminal_processing_job_ids.discard(expired)

    def _ignore_terminal_job(self, job_id: str | None) -> bool:
        return bool(
            getattr(self, "_closing", False)
            or (
                job_id
                and (
                    job_id in getattr(self, "_discarded_live_job_ids", set())
                    or job_id
                    in getattr(self, "_terminal_processing_job_ids", set())
                )
            )
        )

    @Slot()
    def _drain_processing_events(self) -> None:
        self._drain_model_download_events()
        events: list[object] = []
        try:
            events.extend(self.transcription.drain_events())
        except Exception:
            logger.exception("failed to drain transcription events")
        try:
            events.extend(self.media_import.drain_events())
        except Exception:
            logger.exception("failed to drain media import events")
        for event in events:
            self._handle_processing_event(event)
        if events:
            self._refresh_processing_progress()

    def _drain_model_download_events(self) -> None:
        try:
            events = self.model_download_service.poll_events()
        except Exception as exc:
            logger.exception("failed to poll model download service")
            if self._model_loading:
                self._finish_model_load_failed(str(exc))
            return
        for event in events:
            if isinstance(event, ModelDownloadProgress):
                if event.job_id != self._active_model_download_job_id:
                    continue
                self._handle_model_load_progress(
                    ModelLoadProgress(
                        model_size=self._model_load_model,
                        stage=event.stage,
                        downloaded_bytes=event.downloaded_bytes,
                        total_bytes=event.total_bytes,
                        detail=event.detail,
                        updated_at=event.updated_at,
                        speed_bps=event.speed_bps,
                        eta_seconds=event.eta_seconds,
                        route=event.route,
                        engine=event.engine,
                        retry_count=event.retry_count,
                        resumed_bytes=event.resumed_bytes,
                    )
                )
                continue
            if isinstance(event, ModelDownloadResult):
                if event.job_id != self._active_model_download_job_id:
                    continue
                pending = self._pending_stt_download
                self._active_model_download_job_id = None
                self._pending_stt_download = None
                if pending is None:
                    continue
                model, runtime, key = pending
                self._start_model_preload(model, runtime, key, event.path)
                continue
            if isinstance(event, DownloadCancelled):
                if self._active_model_download_job_id is None:
                    continue
                self._active_model_download_job_id = None
                self._pending_stt_download = None
                failed_live_mode = self._model_load_is_live
                had_local_fallback = self._pending_model_load_failure is not None
                self._invalidate_model_load_callbacks()
                self._finish_model_load_ui()
                self._recreate_transcription_after_model_load_failure(
                    live_mode=failed_live_mode
                )
                self._reject_pending_model_load(str(event))
                if not had_local_fallback:
                    self._set_status(
                        "Загрузка модели остановлена; прогресс сохранён"
                    )
                continue
            if isinstance(event, Exception):
                self._active_model_download_job_id = None
                self._pending_stt_download = None
                self._finish_model_load_failed(str(event))

    def _handle_processing_event(self, event: object) -> None:
        if isinstance(event, ModelLoadProgress):
            self._handle_model_load_progress(event)
            return
        job_id = getattr(event, "job_id", None)
        if isinstance(job_id, str) and MainWindow._ignore_terminal_job(self, job_id):
            logger.info(
                "ignoring event for terminal job_id=%s event=%s",
                job_id,
                type(event).__name__,
            )
            return
        if isinstance(event, ProcessingProgress):
            self._processing_jobs[event.job_id] = event
            if event.kind == "media_import":
                self._update_media_import_progress_from_event(event)
            return
        if isinstance(event, SpeakerAssignmentPlan):
            if event.job_id not in self._job_speaker_assignments:
                plan = self.repository.plan_speaker_clusters(
                    event.cluster_results,
                    dialog_id=event.dialog_id,
                    allow_short_neural_clusters=(event.kind == "media_import"),
                )
                self._job_speaker_assignments[event.job_id] = dict(plan.assignments)
                self._job_provisional_speaker_clusters[event.job_id] = set(
                    plan.provisional_cluster_ids
                )
            for pending in self._pending_turn_results.pop(event.job_id, []):
                self._handle_transcribed_turn(pending)
            return
        if isinstance(event, TranscribedTurnResult):
            self._handle_transcribed_turn(event)

    def _handle_transcribed_turn(self, event: TranscribedTurnResult) -> None:
        if MainWindow._ignore_terminal_job(self, event.job_id):
            logger.info(
                "ignoring late transcribed turn for terminal job_id=%s",
                event.job_id,
            )
            return
        if (
            event.job_id
            and event.job_id not in self._job_dialog_ids
            and event.job_id not in self._media_import_item_by_job
            and event.job_id not in self._processing_jobs
        ):
            logger.info("ignoring late transcribed turn for finished job_id=%s", event.job_id)
            return
        if (
            event.result.local_cluster_id is not None
            and event.job_id not in self._job_speaker_assignments
        ):
            self._pending_turn_results.setdefault(event.job_id, []).append(event)
            return
        self._streamed_job_ids.add(event.job_id)
        key = (event.job_id, event.turn_index)
        if key in self._inserted_turn_keys:
            return
        buffered = self._ordered_turn_results.setdefault(event.job_id, {})
        if event.turn_index in buffered:
            return
        buffered[event.turn_index] = event
        self._job_turn_totals[event.job_id] = max(
            event.total_turns,
            self._job_turn_totals.get(event.job_id, 0),
        )
        self._flush_ordered_turn_results(event.job_id)

    def _mark_turn_terminal(
        self,
        job_id: str,
        turn_index: int,
        total_turns: int,
    ) -> None:
        self._job_turn_totals[job_id] = max(
            total_turns,
            self._job_turn_totals.get(job_id, 0),
        )
        self._ordered_turn_terminal.setdefault(job_id, set()).add(turn_index)
        self._inserted_turn_keys.add((job_id, turn_index))
        self._flush_ordered_turn_results(job_id)

    def _flush_ordered_turn_results(self, job_id: str) -> None:
        next_index = self._next_turn_index_by_job.get(job_id, 1)
        buffered = self._ordered_turn_results.setdefault(job_id, {})
        terminal = self._ordered_turn_terminal.setdefault(job_id, set())
        while True:
            if next_index in terminal:
                terminal.discard(next_index)
                next_index += 1
                continue
            event = buffered.pop(next_index, None)
            if event is None:
                break
            self._insert_transcribed_turn(event)
            next_index += 1
        self._next_turn_index_by_job[job_id] = next_index

    def _insert_transcribed_turn(self, event: TranscribedTurnResult) -> None:
        key = (event.job_id, event.turn_index)
        if key in self._inserted_turn_keys:
            return
        if not event.result.text:
            self._inserted_turn_keys.add(key)
            return
        speaker_id = event.result.assigned_speaker_id
        if event.result.local_cluster_id is not None:
            cluster_id = event.result.local_cluster_id
            assignments = self._job_speaker_assignments.setdefault(event.job_id, {})
            speaker_id = assignments.get(cluster_id)
            provisional = self._job_provisional_speaker_clusters.setdefault(
                event.job_id,
                set(),
            )
            if speaker_id is None and cluster_id in provisional:
                speaker_id = self.repository.create_speaker()
                assignments[cluster_id] = speaker_id
                provisional.discard(cluster_id)
            self.repository.assign_recording_speaker(
                event.job_id,
                cluster_id,
                speaker_id,
            )
        result = replace(event.result, assigned_speaker_id=speaker_id)
        previous_progress = self._processing_jobs.get(event.job_id)
        if previous_progress is not None:
            self._processing_jobs[event.job_id] = ProcessingProgress(
                job_id=event.job_id,
                kind=previous_progress.kind,
                stage="saving",
                completed_units=event.turn_index,
                total_units=event.total_turns,
                percent=max(previous_progress.progress_percent, 95),
                label=previous_progress.label,
                detail=f"{event.turn_index}/{event.total_turns}",
                updated_at=time.time(),
            )
            self._refresh_processing_progress()
        try:
            utterance = self.repository.insert_assigned_result(
                result,
                event.dialog_id,
                speaker_id=speaker_id,
                run_repairs=False,
            )
        except Exception as exc:
            logger.exception(
                "failed to insert transcribed turn job_id=%s turn=%s",
                event.job_id,
                event.turn_index,
            )
            self._mark_job_failed(event.job_id, str(exc))
            self._show_warning(str(exc))
            self._inserted_turn_keys.add(key)
            return
        self._inserted_turn_keys.add(key)
        telemetry = self._media_telemetry_by_job.get(event.job_id)
        if telemetry is not None:
            telemetry.saved_turns += 1
        if event.dialog_id == self._active_dialog_id:
            self.chat.append(utterance)
            self._append_bubble(utterance)
            self._scroll_to_bottom()
        if telemetry is None or telemetry.saved_turns % 10 == 0:
            self._load_dialogs(select_dialog_id=self._active_dialog_id, load_chat=False)
        self._set_status("Прослушивание" if self._listening else "Импорт идет")

    def _update_media_import_progress_from_event(
        self, progress: ProcessingProgress
    ) -> None:
        if self._media_import_total <= 0:
            return
        item = self._media_import_item_by_job.get(progress.job_id)
        if item is None:
            item = self._media_import_current_item
        current_index = min(self._media_import_done_count + 1, self._media_import_total)
        file_fraction = progress.progress_percent / 100.0
        if item is not None and self._media_import_total_weight > 0:
            current_weight = self._media_item_weight(item)
            overall = (
                (self._media_import_completed_weight + current_weight * file_fraction)
                / self._media_import_total_weight
            )
            value = max(0, min(99, round(overall * 100)))
        else:
            value = max(
                0,
                min(
                    99,
                    round(
                        (
                            self._media_import_done_count
                            + min(1.0, max(0.0, file_fraction))
                        )
                        / max(1, self._media_import_total)
                        * 100
                    ),
                ),
            )
        name = item.relative_path.name if item is not None else progress.label
        detail = f" · {progress.detail}" if progress.detail else ""
        self.media_import_progress.setValue(value)
        self.media_import_progress.setFormat(
            self._t(
                f"{self._stage_label(progress.stage)} · "
                f"{current_index}/{self._media_import_total} · {name}{detail}"
            )
        )

    def _finish_processing_job(self, job_id: str) -> None:
        self._remember_terminal_processing_job(job_id)
        self._discarded_live_job_ids.discard(job_id)
        live_envelope = self._live_envelopes_by_job.pop(job_id, None)
        self._processing_jobs.pop(job_id, None)
        self._job_dialog_ids.pop(job_id, None)
        self._job_sources.pop(job_id, None)
        self._job_speaker_assignments.pop(job_id, None)
        self._job_provisional_speaker_clusters.pop(job_id, None)
        self._pending_turn_results.pop(job_id, None)
        self._ordered_turn_results.pop(job_id, None)
        self._ordered_turn_terminal.pop(job_id, None)
        self._next_turn_index_by_job.pop(job_id, None)
        self._job_turn_totals.pop(job_id, None)
        self._media_import_item_by_job.pop(job_id, None)
        self._media_telemetry_by_job.pop(job_id, None)
        self._streamed_job_ids.discard(job_id)
        self._inserted_turn_keys = {
            key for key in self._inserted_turn_keys if key[0] != job_id
        }
        self._live_turn_total_by_job.pop(job_id, None)
        self._live_turn_done_by_job.pop(job_id, None)
        self._live_batches_by_job.pop(job_id, None)
        self._live_active_turns = {
            key for key in self._live_active_turns if key[0] != job_id
        }
        try:
            self.repository.cleanup_orphan_default_speakers()
        except Exception:
            logger.exception("failed to clean orphan speakers for job_id=%s", job_id)
        try:
            self._refresh_processing_progress()
        finally:
            if live_envelope is not None:
                self._complete_live_envelope(envelope=live_envelope)

    def _complete_live_envelope(self, *, envelope: LiveBatchEnvelope) -> None:
        scheduler = self._live_scheduler
        if scheduler is None or envelope.session_id != scheduler.session_id:
            return
        try:
            next_envelope = scheduler.complete(envelope)
        except RuntimeError:
            logger.exception(
                "failed to complete live envelope session=%s sequence=%s key=%s",
                envelope.session_id,
                envelope.sequence,
                envelope.device_key,
            )
            return
        self._live_final_latency_seconds.append(
            max(0.0, time.monotonic() - envelope.captured_at)
        )
        if next_envelope is not None:
            self._submit_live_batch(next_envelope.batch, next_envelope)
        self._maybe_finish_live_drain()

    def _clear_processing_jobs(self, kind: str | None = None) -> None:
        job_ids = [
            job_id
            for job_id, progress in self._processing_jobs.items()
            if kind is None or progress.kind == kind
        ]
        for job_id in job_ids:
            self._processing_jobs.pop(job_id, None)
            self._job_dialog_ids.pop(job_id, None)
            self._job_sources.pop(job_id, None)
            self._job_speaker_assignments.pop(job_id, None)
            self._job_provisional_speaker_clusters.pop(job_id, None)
            self._pending_turn_results.pop(job_id, None)
            self._ordered_turn_results.pop(job_id, None)
            self._ordered_turn_terminal.pop(job_id, None)
            self._next_turn_index_by_job.pop(job_id, None)
            self._job_turn_totals.pop(job_id, None)
            self._media_import_item_by_job.pop(job_id, None)
            self._media_telemetry_by_job.pop(job_id, None)
            self._streamed_job_ids.discard(job_id)
            self._inserted_turn_keys = {
                key for key in self._inserted_turn_keys if key[0] != job_id
            }
            self._live_turn_total_by_job.pop(job_id, None)
            self._live_turn_done_by_job.pop(job_id, None)
            self._live_batches_by_job.pop(job_id, None)
            self._live_envelopes_by_job.pop(job_id, None)
            self._live_active_turns = {
                key for key in self._live_active_turns if key[0] != job_id
            }
        self._refresh_processing_progress()

    def _mark_job_failed(self, job_id: str, message: str) -> None:
        previous = self._processing_jobs.get(job_id)
        self._processing_jobs[job_id] = ProcessingProgress(
            job_id=job_id,
            kind=previous.kind if previous is not None else "live_batch",
            stage="failed",
            completed_units=1,
            total_units=1,
            percent=100,
            label=previous.label if previous is not None else job_id,
            detail=message,
            updated_at=time.time(),
        )
        try:
            self.repository.cleanup_orphan_default_speakers()
        except Exception:
            logger.exception(
                "failed to clean orphan speakers while marking job failed job_id=%s",
                job_id,
            )
        self._refresh_processing_progress()

    def _refresh_processing_progress(self) -> None:
        if self._model_loading:
            return
        active_jobs = [
            progress
            for progress in self._processing_jobs.values()
            if progress.stage not in {"done", "failed"}
        ]
        if not active_jobs:
            self.processing_progress.setValue(0)
            self.processing_progress.setFormat(self._t("Обработка: idle"))
            return
        if self._importing_media:
            media_jobs = [job for job in active_jobs if job.kind == "media_import"]
            selected = max(media_jobs or active_jobs, key=lambda job: job.updated_at)
            queue_count = (
                len(self._media_import_queue)
                + len(self._media_turn_queue)
                + len(self._media_active_turns)
                + (1 if self._media_import_current_item else 0)
            )
        else:
            live_jobs = [job for job in active_jobs if job.kind == "live_batch"]
            selected = max(live_jobs or active_jobs, key=lambda job: job.updated_at)
            queue_count = len(live_jobs) + len(self._live_active_turns)
        value = selected.progress_percent
        self.processing_progress.setValue(value)
        detail = f" · {selected.detail}" if selected.detail else ""
        queue_text = f" · очередь: {queue_count}" if queue_count > 1 else ""
        worker_text = (
            f" · workers {self._media_import_adaptive_limit}→{self._media_import_max_inflight_turns}"
            if self._importing_media
            else ""
        )
        self.processing_progress.setFormat(
            self._t(
                f"Обработка: {self._stage_label(selected.stage)} {value}%"
                f" · {selected.label}{detail}{queue_text}{worker_text}"
            )
        )

    @staticmethod
    def _stage_label(stage: str) -> str:
        labels = {
            "extracting": "извлечение",
            "speech_scan": "поиск речи",
            "voiceprint_windows": "анализ голосов",
            "turn_cutting": "нарезка",
            "transcribing": "транскрибация",
            "saving": "сохранение",
            "done": "готово",
            "failed": "ошибка",
        }
        return labels.get(stage, stage)

    @Slot()
    def _rebuild_active_dialog_speakers(self) -> None:
        if self._edit_session is not None and not self._resolve_pending_edit():
            return
        if self._active_dialog_id is None:
            self._show_info("Выберите диалог.")
            return
        if self._listening or self._importing_media:
            self._show_info("Остановите запись или импорт перед пересборкой.")
            return
        if not self._confirm(
            "Пересобрать собеседников в выбранном диалоге?\n"
            "Текст и времена фраз останутся, speaker labels будут назначены заново."
        ):
            return
        try:
            self.repository.rebuild_dialog_speakers(self._active_dialog_id)
        except Exception as exc:
            self._show_warning(str(exc))
            return
        self._load_history()
        self._set_status("Собеседники пересобраны")

    @Slot(object, object)
    def _dialog_selection_changed(self, current, previous) -> None:  # type: ignore[no-untyped-def]
        if self._loading_dialogs:
            return
        if current is None:
            if self._edit_session is not None and not self._resolve_pending_edit():
                self._restore_active_dialog_selection()
                return
            self._active_dialog_id = None
            self._load_dialog_history()
            return

        dialog_id = current.data(Qt.UserRole)
        if dialog_id is None:
            return
        dialog_id = int(dialog_id)

        if self._listening:
            self._show_info("Остановите запись перед сменой диалога.")
            self._restore_active_dialog_selection()
            return

        if dialog_id == self._active_dialog_id:
            return
        if self._edit_session is not None and not self._resolve_pending_edit():
            self._restore_active_dialog_selection()
            return
        self._active_dialog_id = dialog_id
        self._load_dialog_history()

    def _restore_active_dialog_selection(self) -> None:
        self._loading_dialogs = True
        try:
            for row in range(self.dialog_list.count()):
                item = self.dialog_list.item(row)
                if item is not None and item.data(Qt.UserRole) == self._active_dialog_id:
                    self.dialog_list.setCurrentRow(row)
                    return
            self.dialog_list.clearSelection()
        finally:
            self._loading_dialogs = False

    def _selected_speaker_ids(self) -> list[int]:
        ids: set[int] = set()
        for item in self.speakers_table.selectedItems():
            speaker_id = item.data(Qt.UserRole)
            if speaker_id is not None:
                ids.add(int(speaker_id))
        return sorted(ids)

    @Slot()
    def _rename_selected_speaker(self) -> None:
        if self._edit_session is not None and not self._resolve_pending_edit():
            return
        if self._is_busy():
            self._show_info("Остановите текущую операцию перед переименованием.")
            return
        speaker_ids = self._selected_speaker_ids()
        if len(speaker_ids) != 1:
            self._show_info("Выберите ровно одного собеседника.")
            return
        speaker_id = speaker_ids[0]
        current_name = ""
        for speaker in self.repository.list_speakers():
            if speaker.id == speaker_id:
                current_name = speaker.canonical_display_name
                break
        new_name, ok = self._get_text(
            "Имя собеседника:",
            text=current_name,
        )
        if not ok:
            return
        try:
            self.repository.rename_speaker(speaker_id, new_name)
        except Exception as exc:
            self._show_warning(str(exc))
            return
        self._load_history()

    @Slot()
    def _merge_selected_speakers(self) -> None:
        if self._edit_session is not None and not self._resolve_pending_edit():
            return
        if self._is_busy():
            self._show_info("Остановите текущую операцию перед объединением.")
            return
        speaker_ids = self._selected_speaker_ids()
        if len(speaker_ids) < 2:
            self._show_info("Выберите хотя бы двух собеседников.")
            return

        speakers_by_id = {
            speaker.id: speaker for speaker in self.repository.list_speakers()
            if speaker.id in speaker_ids
        }
        choices = [
            f"{speaker.id}: {speaker.canonical_display_name}"
            for speaker in speakers_by_id.values()
        ]
        target_label, ok = self._get_item(
            "Объединить в:",
            choices,
        )
        if not ok or not target_label:
            return
        target_id = int(target_label.split(":", 1)[0])
        source_ids = [speaker_id for speaker_id in speaker_ids if speaker_id != target_id]
        try:
            self.repository.merge_speakers(source_ids, target_id)
        except Exception as exc:
            self._show_warning(str(exc))
            return
        self._load_history()

    @Slot()
    def _delete_selected_speaker_label(self) -> None:
        if self._edit_session is not None and not self._resolve_pending_edit():
            return
        if self._is_busy():
            self._show_info("Остановите текущую операцию перед удалением метки.")
            return
        speaker_ids = self._selected_speaker_ids()
        if not speaker_ids:
            self._show_info("Выберите хотя бы одного собеседника.")
            return
        try:
            canonical_speaker_ids = sorted(
                {
                    self.repository.resolve_canonical_speaker_id(speaker_id)
                    for speaker_id in speaker_ids
                }
            )
        except Exception as exc:
            self._show_warning(str(exc))
            return
        if not self._confirm(
            f"Вы хотите удалить {len(canonical_speaker_ids)} собеседников, вы уверены?"
        ):
            return
        try:
            for speaker_id in canonical_speaker_ids:
                self.repository.delete_speaker_label(speaker_id)
        except Exception as exc:
            self._show_warning(str(exc))
            return
        self._load_history()

    def _append_bubble(self, utterance: Utterance, refresh_search: bool = True) -> None:
        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(0)
        bubble = Bubble(
            utterance,
            self._t,
            on_edit_requested=self._begin_utterance_edit,
            on_save_requested=self._save_utterance_edit,
            on_cancel_requested=self._cancel_utterance_edit,
        )
        bubble.edit_button.setEnabled(self._ui_state() == "idle")
        if alignment_for_source(utterance.source) == "right":
            row_layout.addStretch(1)
            row_layout.addWidget(bubble)
        else:
            row_layout.addWidget(bubble)
            row_layout.addStretch(1)
        try:
            chat_index = next(
                index
                for index, item in enumerate(self.chat.utterances)
                if item.id == utterance.id
            )
        except StopIteration:
            chat_index = self.chat_layout.count() - 1
        self.chat_layout.insertWidget(
            min(chat_index, self.chat_layout.count() - 1),
            row,
        )
        self._chat_bubbles_by_utterance_id[utterance.id] = bubble
        self._chat_rows_by_utterance_id[utterance.id] = row
        if refresh_search and self._chat_search_query:
            self._rebuild_chat_search(reset_index=False)

    def _scroll_to_bottom(self) -> None:
        bar = self.scroll_area.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _new_transcription_service(
        self,
        model_size: str,
        model_path: str | None = None,
        *,
        live_mode: bool = False,
    ) -> TranscriptionService:
        runtime = self._runtime_for_model(model_size)
        effective_model_path = model_path
        if (
            effective_model_path is None
            and self._whisper_model_path_model == model_size
        ):
            effective_model_path = self._whisper_model_path
        return TranscriptionService(
            model_size=model_size,
            runtime=runtime,
            max_workers=(
                1
                if live_mode
                else self._transcription_worker_count(
                    model_size,
                    runtime,
                    self.transcription_settings.worker_limit,
                )
            ),
            download_route=self.model_download_settings.route_mode,
            download_profile=self.model_download_settings.profile,
            model_path=effective_model_path,
            live_mode=live_mode,
        )

    def _new_media_import_service(self, model_size: str) -> MediaImportService:
        runtime = self._runtime_for_model(model_size)
        return MediaImportService(
            model_size=model_size,
            runtime=runtime,
            diarization_backend=self.transcription_settings.diarization_backend,
        )

    def _new_summary_backend(self):
        settings = getattr(self, "summary_settings", SummarySettings())
        backend = self._effective_summary_backend(settings.backend)
        if backend == SUMMARY_BACKEND_API:
            return OpenAICompatibleSummaryService(settings.active_api_profile())
        if backend == SUMMARY_BACKEND_OLLAMA:
            return OllamaService()
        return BuiltinGgufSummaryService(
            device_mode=settings.device_mode,
            device_index=settings.device_index,
            local_model_path=settings.local_gguf_path,
            download_route=self.model_download_settings.route_mode,
            download_profile=self.model_download_settings.profile,
        )

    @staticmethod
    def _stop_worker_service(service: object, *, force: bool) -> None:
        stop = getattr(service, "stop", None)
        if not callable(stop):
            return
        if isinstance(service, (TranscriptionService, MediaImportService)):
            stop(wait=False, force=force)
        else:
            # Test doubles and third-party service adapters may expose the
            # older stop(wait) contract.
            stop(wait=False)

    def closeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if self._closing:
            super().closeEvent(event)
            return
        if self._edit_session is not None and not self._resolve_pending_edit():
            event.ignore()
            return
        if self._live_session.state is not LiveSessionState.IDLE:
            event.ignore()
            self._close_after_live_drain = True
            if self._live_session.state is LiveSessionState.LISTENING:
                self.stop_listening()
            else:
                self._maybe_finish_live_drain()
            self._set_status("Закрываю приложение после сохранения live-записи")
            return
        capture_already_stopped = self._close_after_live_drain
        self._closing = True
        self._invalidate_model_load_callbacks()
        self._pending_after_model_load = None
        self._pending_model_load_failure = None
        self._local_fallback_waiters.clear()
        self._cloud_local_fallback_pending = False
        self._local_fallback_target = None

        def teardown(label: str, action: Callable[[], None]) -> None:
            try:
                action()
            except Exception:
                logger.exception("failed during window teardown phase=%s", label)

        try:
            persist_pending_sidebar_move = self._sidebar_width_save_timer.isActive()
            self._sidebar_width_save_timer.stop()
            self.live_drain_watchdog.stop()
            if persist_pending_sidebar_move:
                teardown("persist_sidebar", self._persist_sidebar_width)

            live_job_ids = set(self._live_envelopes_by_job)
            live_job_ids.update(self._live_batches_by_job)
            live_job_ids.update(job_id for job_id, _ in self._live_active_turns)
            self._discarded_live_job_ids.update(live_job_ids)
            for job_id in live_job_ids:
                self._remember_terminal_processing_job(job_id)
                self._processing_jobs.pop(job_id, None)
                self._job_dialog_ids.pop(job_id, None)
                self._job_sources.pop(job_id, None)
                self._job_speaker_assignments.pop(job_id, None)
                self._job_provisional_speaker_clusters.pop(job_id, None)
                self._pending_turn_results.pop(job_id, None)
            self._live_envelopes_by_job.clear()
            self._live_batches_by_job.clear()
            self._live_active_turns.clear()
            if self._live_scheduler is not None:
                teardown("cancel_live_scheduler", self._live_scheduler.cancel_all)
            if self._live_session.state is not LiveSessionState.IDLE:
                teardown("abort_live_session", self._live_session.abort)

            # Native audio shutdown may block in an OS API.  Never hold the
            # GUI teardown hostage: callbacks are already tombstoned above.
            capture_thread = self._live_capture_stop_thread
            if not capture_already_stopped and (
                capture_thread is None or not capture_thread.is_alive()
            ):
                capture_thread = threading.Thread(
                    target=lambda: teardown("audio_backend", self.audio_backend.stop),
                    name="live-capture-close",
                    daemon=True,
                )
                self._live_capture_stop_thread = capture_thread
                capture_thread.start()
            if capture_thread is not None:
                capture_thread.join(timeout=5.0)
            if capture_thread is not None and capture_thread.is_alive():
                logger.error("audio backend did not stop within close timeout")

            if self._model_install_cancel_event is not None:
                self._model_install_cancel_event.set()
            if self._model_install_future is not None:
                self._model_install_future.cancel()
            teardown("model_download", self.model_download_service.close)
            teardown(
                "transcription",
                lambda: self._stop_worker_service(self.transcription, force=True),
            )
            teardown(
                "media_import",
                lambda: self._stop_worker_service(self.media_import, force=True),
            )
            teardown("temporary_media", self._cleanup_current_media_audio)

            def close_summary_backend() -> None:
                backend = self.summary_service.backend
                job_service = self._summary_model_job_service
                services = []
                if job_service is not None:
                    services.append(job_service)
                if backend is not job_service:
                    services.append(backend)
                for service in services:
                    close = getattr(service, "close", None)
                    if callable(close):
                        close()

            teardown("summary_backend", close_summary_backend)
            teardown(
                "summary_executor",
                lambda: self._summary_executor.shutdown(
                    wait=False,
                    cancel_futures=True,
                ),
            )
            if self.auth_client is not None:
                teardown("cloud_auth", self.auth_client.close)
            if self.cloud_processing is not None:
                teardown("cloud_processing", self.cloud_processing.close)
            elif self.cloud_api is not None:
                teardown("cloud_api", self.cloud_api.close)
            teardown(
                "cloud_executor",
                lambda: self._cloud_executor.shutdown(
                    wait=False,
                    cancel_futures=True,
                ),
            )
            teardown(
                "model_install_executor",
                lambda: self._model_install_executor.shutdown(
                    wait=False,
                    cancel_futures=True,
                ),
            )
            teardown("repository", self.repository.close)
        finally:
            super().closeEvent(event)


def run() -> int:
    app = QApplication([])
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setOrganizationName(APP_NAME)
    app.setDesktopFileName("pretty-listener")
    icon = QIcon(str(app_icon_path()))
    if not icon.isNull():
        app.setWindowIcon(icon)
    repository = TranscriptRepository()
    window = MainWindow(repository=repository, audio_backend=create_audio_backend())
    window.show()
    return app.exec()
