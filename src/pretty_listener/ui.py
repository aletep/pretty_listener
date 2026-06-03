from __future__ import annotations

import concurrent.futures
import html
import os
import time
import uuid
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Callable

from .audio import LinuxPulseAudioBackend
from .chat_model import ChatTranscript, alignment_for_source
from .chat_export import ChatExporter
from .config import (
    ACTIVITY_IDLE_SECONDS,
    APP_NAME,
    DEFAULT_MODEL_SIZE,
    MODEL_CHOICES,
    available_memory_mb,
    database_path,
    transcription_submit_memory_required_mb,
    transcription_model_download_mb,
    transcription_model_memory_mb,
    transcription_worker_count,
    unsafe_transcription_workers_allowed,
)
from .diagnostics import get_logger
from .media_import import (
    MediaFileAnalysis,
    MediaFileTranscription,
    MediaImportService,
    discover_media_files,
    media_filter,
    missing_media_tools,
    probe_media_duration_seconds,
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
from .speaker_turns import SpeakerTurnCoalescer
from .settings import (
    ChatExportSettings,
    DEVICE_AUTO,
    DEVICE_CPU,
    DEVICE_CUDA,
    TranscriptionSettings,
    cpu_worker_limit,
    load_chat_export_settings,
    load_transcription_settings,
    save_chat_export_settings,
    save_transcription_settings,
)
from .storage import TranscriptRepository
from .transcription import (
    TranscriptionService,
    WhisperRuntime,
    list_whisper_devices,
    resolve_whisper_runtime,
    turns_to_assignment_results,
)


def _import_qt():
    try:
        from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal, Slot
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
            QProgressBar,
            QPushButton,
            QScrollArea,
            QSizePolicy,
            QSpinBox,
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
        "QObject": QObject,
        "Qt": Qt,
        "QTimer": QTimer,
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
        "QProgressBar": QProgressBar,
        "QPushButton": QPushButton,
        "QScrollArea": QScrollArea,
        "QSizePolicy": QSizePolicy,
        "QSpinBox": QSpinBox,
        "QTableWidget": QTableWidget,
        "QTableWidgetItem": QTableWidgetItem,
        "QTabWidget": QTabWidget,
        "QVBoxLayout": QVBoxLayout,
        "QWidget": QWidget,
    }


qt = _import_qt()
QEvent = qt["QEvent"]
QObject = qt["QObject"]
Qt = qt["Qt"]
QTimer = qt["QTimer"]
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
QProgressBar = qt["QProgressBar"]
QPushButton = qt["QPushButton"]
QScrollArea = qt["QScrollArea"]
QSizePolicy = qt["QSizePolicy"]
QSpinBox = qt["QSpinBox"]
QTableWidget = qt["QTableWidget"]
QTableWidgetItem = qt["QTableWidgetItem"]
QTabWidget = qt["QTabWidget"]
QVBoxLayout = qt["QVBoxLayout"]
QWidget = qt["QWidget"]

POPUP_MIN_WIDTH = 540
POPUP_MIN_HEIGHT = 300
POPUP_MESSAGE_STYLE = (
    "QLabel{min-width: 360px; max-width: 560px; min-height: 80px;} "
    "QPushButton{min-width: 96px; padding: 8px 14px;}"
)
logger = get_logger()


class AppSignals(QObject):
    batch_ready = Signal(object)
    activity_changed = Signal(object)
    transcription_ready = Signal(object)
    transcription_failed = Signal(str)
    live_analysis_ready = Signal(object)
    live_turn_ready = Signal(object)
    media_analysis_ready = Signal(object)
    media_turn_ready = Signal(object)
    media_turn_failed = Signal(object)
    media_import_ready = Signal(object)
    media_import_failed = Signal(object)
    model_load_ready = Signal(object)
    model_load_failed = Signal(str)
    processing_failed = Signal(object)
    status_changed = Signal(str)


@dataclass(frozen=True)
class MediaImportQueueItem:
    media_path: Path
    relative_path: Path
    dialog_id: int
    duration_seconds: float | None = None
    job_id: str | None = None


@dataclass(frozen=True)
class MediaTurnQueueItem:
    media_item: MediaImportQueueItem
    turn: SpeakerTurn
    turn_index: int
    total_turns: int
    file_index: int


@dataclass
class MediaImportTelemetry:
    planned_turns: int = 0
    completed_turns: int = 0
    empty_turns: int = 0
    failed_turns: int = 0
    saved_turns: int = 0


@dataclass(frozen=True)
class ChatSearchMatch:
    utterance_id: int
    start: int
    end: int


def recognition_dialog_title(base_name: str, recognized_at: datetime | None = None) -> str:
    clean_name = base_name.strip() or "Импорт"
    stamp = (recognized_at or datetime.now()).strftime("%d.%m.%Y %H:%M")
    return f"{clean_name} · {stamp}"


class Bubble(QWidget):
    def __init__(self, utterance: Utterance) -> None:
        super().__init__()
        self.utterance = utterance
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(4)

        who = "Я" if utterance.source == "self" else (
            utterance.speaker_display_name or "Собеседник"
        )
        stamp = datetime.fromtimestamp(utterance.started_at).strftime("%H:%M:%S")
        language = f" · {utterance.language}" if utterance.language else ""

        self.meta_label = QLabel(f"{who} · {stamp}{language}")
        self.meta_label.setTextFormat(Qt.PlainText)
        self.meta_label.setObjectName("bubbleMeta")
        self.text_label = QLabel(utterance.text or "...")
        self.text_label.setTextFormat(Qt.PlainText)
        self.text_label.setWordWrap(True)
        self.text_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.text_label.setObjectName("bubbleText")

        layout.addWidget(self.meta_label)
        layout.addWidget(self.text_label)
        self.setObjectName("selfBubble" if utterance.source == "self" else "remoteBubble")
        self.setMaximumWidth(560)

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
        audio_backend: LinuxPulseAudioBackend,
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
        self.chat_exporter = ChatExporter()
        self._whisper_runtime_model = self.transcription_settings.model_size
        self._whisper_runtime = self._resolve_runtime_for_settings(
            self.transcription_settings.model_size
        )
        self.transcription = self._new_transcription_service(
            self.transcription_settings.model_size
        )
        self.media_import = self._new_media_import_service(
            self.transcription_settings.model_size
        )
        self._listening = False
        self._importing_media = False
        self._model_loading = False
        self._pending_after_model_load: Callable[[], None] | None = None
        self._model_load_key: tuple[str, str, str, int] | None = None
        self._model_load_started_at: float | None = None
        self._model_load_model = ""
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
        self._media_import_completed_weight = 0.0
        self._media_import_total_weight = 0.0
        self._media_import_item_by_job: dict[str, MediaImportQueueItem] = {}
        self._media_turn_queue: list[MediaTurnQueueItem] = []
        self._media_active_turns: dict[tuple[str, int], MediaTurnQueueItem] = {}
        self._media_telemetry_by_job: dict[str, MediaImportTelemetry] = {}
        self._media_import_max_inflight_turns = self._transcription_worker_count(
            self.transcription_settings.model_size,
            self._whisper_runtime,
            self.transcription_settings.worker_limit,
        )
        self._media_import_warmed_turn_slots = 0
        self._processing_jobs: dict[str, ProcessingProgress] = {}
        self._job_dialog_ids: dict[str, int] = {}
        self._job_speaker_assignments: dict[str, dict[int, int | None]] = {}
        self._pending_turn_results: dict[str, list[TranscribedTurnResult]] = {}
        self._streamed_job_ids: set[str] = set()
        self._inserted_turn_keys: set[tuple[str, int]] = set()
        self._job_sources: dict[str, Source] = {}
        self._live_active_turns: set[tuple[str, int]] = set()
        self._live_turn_total_by_job: dict[str, int] = {}
        self._live_turn_done_by_job: dict[str, int] = {}
        self._chat_bubbles_by_utterance_id: dict[int, Bubble] = {}
        self._chat_rows_by_utterance_id: dict[int, QWidget] = {}
        self._chat_search_query = ""
        self._chat_search_matches: list[ChatSearchMatch] = []
        self._chat_search_index = -1
        self._applying_theme = False
        self._dark_theme: bool | None = None

        self.setWindowTitle(APP_NAME)
        self.resize(900, 720)
        self._build_ui()
        self._connect_signals()
        self._load_history()

    def _build_ui(self) -> None:
        root = QWidget()
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(16, 12, 16, 16)
        root_layout.setSpacing(12)

        dialog_panel = QWidget()
        dialog_panel.setObjectName("dialogPanel")
        dialog_panel.setFixedWidth(300)
        dialog_layout = QVBoxLayout(dialog_panel)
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
        root_layout.addWidget(dialog_panel)

        main_panel = QWidget()
        main_panel.setObjectName("mainPanel")
        main_layout = QVBoxLayout(main_panel)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(10)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.start_button = QPushButton("●")
        self.start_button.setObjectName("startButton")
        self.start_button.setToolTip("Start / продолжить")
        self.pause_button = QPushButton("Ⅱ")
        self.pause_button.setObjectName("pauseButton")
        self.pause_button.setToolTip("Пауза импорта")
        self.stop_button = QPushButton("■")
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
        self.status_label = QLabel("Idle")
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
        toolbar.addWidget(self.settings_button)
        main_layout.addLayout(toolbar)

        meters = QHBoxLayout()
        meters.setSpacing(10)
        self.input_meter = self._make_meter("Input", "inputMeter")
        self.output_meter = self._make_meter("Output", "outputMeter")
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
        for button in (
            self.chat_tab_button,
            self.speakers_tab_button,
            self.download_tab_button,
        ):
            button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        navigation_layout.addWidget(self.chat_tab_button)
        navigation_layout.addWidget(self.speakers_tab_button)
        navigation_layout.addWidget(self.download_tab_button)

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
        self.chat_search_input.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.chat_search_count_label = QLabel("0/0")
        self.chat_search_count_label.setObjectName("chatSearchCount")
        self.chat_search_count_label.setMinimumWidth(38)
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

        download_tab = QWidget()
        download_layout = QVBoxLayout(download_tab)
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
        download_layout.addStretch(1)

        self.tabs.addTab(chat_tab, "Чат")
        self.tabs.addTab(speakers_tab, "Собеседники")
        self.tabs.addTab(download_tab, "Скачивание")
        main_layout.addWidget(self.tabs, 1)
        root_layout.addWidget(main_panel, 1)

        self.setCentralWidget(root)
        self._load_export_settings_to_controls()
        self._refresh_tab_switch_buttons()
        self._refresh_settings_summary()
        self._apply_theme()

    def _apply_theme(self) -> None:
        palette = QApplication.palette()
        window_color = palette.window().color()
        is_dark = window_color.value() < 128
        if self._applying_theme:
            return
        if self._dark_theme == is_dark and self.styleSheet():
            return
        colors = self._theme_colors(is_dark)
        self._applying_theme = True
        self._dark_theme = is_dark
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
                font-size: 18px;
                font-weight: 700;
                min-width: 36px;
            }}
            QPushButton#pauseButton {{
                color: {colors["pause"]};
                font-size: 16px;
                font-weight: 700;
                min-width: 36px;
            }}
            QPushButton#stopButton {{
                color: {colors["record"]};
                font-size: 14px;
                font-weight: 700;
                min-width: 36px;
            }}
            QPushButton#settingsButton {{
                min-width: 46px;
                min-height: 38px;
                padding: 6px 10px;
                font-size: 22px;
                font-weight: 700;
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
            #settingsWarning {{
                color: {colors["record"]};
                font-weight: 600;
            }}
            #settingsHint {{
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
            #meterDivider {{
                background: {colors["border"]};
            }}
            #chatScroll {{
                border: 1px solid {colors["border"]};
                border-radius: 8px;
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
            """
            )
        finally:
            self._applying_theme = False

    @staticmethod
    def _theme_colors(is_dark: bool) -> dict[str, str]:
        if is_dark:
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

    def _connect_signals(self) -> None:
        self.start_button.clicked.connect(self._start_or_resume)
        self.pause_button.clicked.connect(self._pause_current_work)
        self.stop_button.clicked.connect(self._stop_current_work)
        self.new_dialog_button.clicked.connect(self._create_new_dialog)
        self.recognize_button.clicked.connect(self._recognize_media)
        self.rename_dialog_button.clicked.connect(self._rename_selected_dialog)
        self.delete_dialog_button.clicked.connect(self._delete_selected_dialog)
        self.dialog_list.currentItemChanged.connect(self._dialog_selection_changed)
        self.model_combo.currentTextChanged.connect(self._model_changed)
        self.settings_button.clicked.connect(self._open_settings_dialog)
        self.export_save_button.clicked.connect(self._export_active_dialog)
        self.chat_tab_button.clicked.connect(lambda: self.tabs.setCurrentIndex(0))
        self.speakers_tab_button.clicked.connect(lambda: self.tabs.setCurrentIndex(1))
        self.download_tab_button.clicked.connect(lambda: self.tabs.setCurrentIndex(2))
        self.tabs.currentChanged.connect(self._refresh_tab_switch_buttons)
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
        self.signals.batch_ready.connect(self._on_batch_ready)
        self.signals.activity_changed.connect(self._on_activity_changed)
        self.signals.transcription_ready.connect(self._on_transcription_ready)
        self.signals.transcription_failed.connect(self._on_transcription_failed)
        self.signals.live_analysis_ready.connect(self._on_live_analysis_ready)
        self.signals.live_turn_ready.connect(self._on_live_turn_ready)
        self.signals.media_analysis_ready.connect(self._on_media_analysis_ready)
        self.signals.media_turn_ready.connect(self._on_media_turn_ready)
        self.signals.media_turn_failed.connect(self._on_media_turn_failed)
        self.signals.media_import_ready.connect(self._on_media_import_ready)
        self.signals.media_import_failed.connect(self._on_media_import_failed)
        self.signals.model_load_ready.connect(self._on_model_load_ready)
        self.signals.model_load_failed.connect(self._on_model_load_failed)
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

    @Slot()
    def _refresh_tab_switch_buttons(self) -> None:
        if not hasattr(self, "tabs"):
            return
        current_index = self.tabs.currentIndex()
        buttons = (
            self.chat_tab_button,
            self.speakers_tab_button,
            self.download_tab_button,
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
        details = f"{dialog.utterance_count} фраз"
        if dialog.last_utterance_at is not None:
            details = (
                f"{details} · "
                f"{datetime.fromtimestamp(dialog.last_utterance_at).strftime('%d.%m %H:%M')}"
            )
        return f"{dialog.title}\n{details}"

    def _load_dialog_history(self) -> None:
        self._clear_chat()
        if self._active_dialog_id is None:
            self.chat.load([])
            self._rebuild_chat_search(reset_index=True)
            self._update_start_enabled()
            return
        self.chat.load(self.repository.list_utterances(self._active_dialog_id))
        for utterance in self.chat.utterances:
            self._append_bubble(utterance, refresh_search=False)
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
        if self._listening:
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
        self._ensure_model_loaded_then("live-записи", self._start_listening_after_model)

    def _start_listening_after_model(self) -> None:
        if self._listening or self._importing_media or self._active_dialog_id is None:
            return
        self._activity_by_device.clear()
        self._refresh_activity_bars()
        try:
            self.transcription.start()
            self.audio_backend.start(
                on_batch=self.signals.batch_ready.emit,
                on_status=self.signals.status_changed.emit,
                on_activity=self.signals.activity_changed.emit,
            )
        except Exception as exc:
            logger.exception("failed to start listening")
            self._show_critical(str(exc))
            self.transcription.stop(wait=False)
            return
        self._listening = True
        self._refresh_transport_state()
        self._set_status("Listening")

    @Slot()
    def stop_listening(self) -> None:
        if not self._listening:
            return
        self.audio_backend.stop()
        self.transcription.stop(wait=False)
        self.transcription = self._new_transcription_service(self.model_combo.currentText())
        self._preloaded_model_keys.clear()
        self._clear_processing_jobs(kind="live_batch")
        self._listening = False
        self._activity_by_device.clear()
        self._refresh_activity_bars()
        self._refresh_transport_state()
        self._set_status("Stopped")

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
        self._refresh_whisper_runtime(model_size)
        self._refresh_media_import_worker_limit(model_size)
        self.transcription = self._new_transcription_service(model_size)
        self.media_import = self._new_media_import_service(model_size)
        self._refresh_settings_summary()

    @Slot(object)
    def _on_batch_ready(self, batch: AudioBatch) -> None:
        dialog_id = self._active_dialog_id
        if dialog_id is None:
            self.signals.transcription_failed.emit("No active dialog selected.")
            return
        job_id = self._new_job_id("live")
        self._job_dialog_ids[job_id] = dialog_id
        self._job_sources[job_id] = batch.source
        if batch.source == "remote":
            try:
                future = self.transcription.submit_batch_analysis(
                    batch,
                    dialog_id=dialog_id,
                    job_id=job_id,
                )
            except Exception as exc:
                logger.exception("failed to submit live analysis job_id=%s", job_id)
                self.signals.transcription_failed.emit(str(exc))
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
            self.signals.transcription_failed.emit(str(exc))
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
        try:
            turns = future.result()
        except Exception as exc:
            logger.exception("live analysis future failed job_id=%s", job_id)
            self.signals.processing_failed.emit((job_id, str(exc)))
            self.signals.transcription_failed.emit(str(exc))
        else:
            self.signals.live_analysis_ready.emit((turns, dialog_id, job_id))

    @Slot(object)
    def _on_live_analysis_ready(self, payload) -> None:  # type: ignore[no-untyped-def]
        self._drain_processing_events()
        turns, dialog_id, job_id = payload
        turns = self._coalesce_speaker_turns(job_id, turns)
        if not turns:
            self._finish_processing_job(job_id)
            self._set_status("Listening" if self._listening else "Idle")
            return
        total_turns = len(turns)
        self._live_turn_total_by_job[job_id] = total_turns
        self._live_turn_done_by_job[job_id] = 0
        label = f"remote: {turns[0].device_name or 'audio'}"
        for index, turn in enumerate(turns, start=1):
            key = (job_id, index)
            self._live_active_turns.add(key)
            try:
                future = self.transcription.submit_turn(
                    turn,
                    dialog_id=dialog_id,
                    job_id=job_id,
                    turn_index=index,
                    total_turns=total_turns,
                    file_index=None,
                    kind="live_batch",
                    label=label,
                )
            except Exception as exc:
                logger.exception(
                    "failed to submit live turn job_id=%s turn=%s",
                    job_id,
                    index,
                )
                self._live_active_turns.discard(key)
                self._mark_job_failed(job_id, str(exc))
                self.signals.transcription_failed.emit(str(exc))
                return
            future.add_done_callback(
                lambda done, queue_key=key: self._on_live_turn_future_done(
                    done,
                    queue_key,
                )
            )
        self._set_status("Transcribing")

    def _on_live_turn_future_done(
        self,
        future: concurrent.futures.Future[TranscriptionResult],
        key: tuple[str, int],
    ) -> None:
        if key not in self._live_active_turns:
            return
        try:
            result = future.result()
        except Exception as exc:
            logger.exception("live turn future failed key=%s", key)
            self._live_active_turns.discard(key)
            self.signals.processing_failed.emit((key[0], str(exc)))
            self.signals.transcription_failed.emit(str(exc))
        else:
            self.signals.live_turn_ready.emit((key, result))

    @Slot(object)
    def _on_live_turn_ready(self, payload) -> None:  # type: ignore[no-untyped-def]
        key, result = payload
        if key not in self._live_active_turns:
            return
        self._live_active_turns.discard(key)
        self._drain_processing_events()
        job_id, turn_index = key
        dialog_id = self._job_dialog_ids.get(job_id)
        total_turns = self._live_turn_total_by_job.get(job_id, 1)
        if dialog_id is not None and key not in self._inserted_turn_keys and result.text:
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
        done_count = self._live_turn_done_by_job.get(job_id, 0) + 1
        self._live_turn_done_by_job[job_id] = done_count
        if done_count >= total_turns:
            self._finish_processing_job(job_id)
            self._set_status("Listening" if self._listening else "Idle")

    @Slot(object)
    def _on_activity_changed(self, activity: ActivityUpdate) -> None:
        self._activity_by_device[(activity.source, activity.device_name)] = activity
        self._refresh_activity_bars()

    def _on_future_done(
        self,
        future: concurrent.futures.Future,
        dialog_id: int,
        job_id: str | None = None,
    ) -> None:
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
        self._drain_processing_events()
        if len(payload) == 3:
            output, dialog_id, job_id = payload
        else:
            output, dialog_id = payload
            job_id = None
        if job_id is not None and job_id in self._streamed_job_ids:
            self._finish_processing_job(job_id)
            self._set_status("Listening" if self._listening else "Idle")
            return
        results = output if isinstance(output, list) else [output]
        results = [result for result in results if result.text]
        if not results:
            if job_id is not None:
                self._finish_processing_job(job_id)
            self._set_status("Listening" if self._listening else "Idle")
            return
        if len(results) > 1 or any(result.local_cluster_id is not None for result in results):
            utterances = self.repository.insert_media_results(results, dialog_id)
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
        self._set_status("Listening" if self._listening else "Idle")

    @Slot(str)
    def _on_transcription_failed(self, message: str) -> None:
        self._set_status("Transcription error")
        self._show_warning(message)

    @Slot(object)
    def _on_media_import_ready(self, payload) -> None:  # type: ignore[no-untyped-def]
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
        self._drain_processing_events()
        item, message = payload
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
            self._mark_job_failed(str(job_id), str(message))

    @Slot(str)
    def _set_status(self, message: str) -> None:
        self.status_label.setText(message)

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
        dialog.exec()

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
        return bool(dialog.exec())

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
        ok = bool(dialog.exec())
        return line_edit.text(), ok

    def _get_item(self, label: str, choices: list[str]) -> tuple[str, bool]:
        dialog = self._make_popup_dialog()
        layout = self._make_popup_layout(dialog)
        layout.addWidget(self._make_popup_label(label))
        combo = QComboBox()
        combo.addItems(choices)
        combo.setEditable(False)
        layout.addWidget(combo)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("OK")
        buttons.button(QDialogButtonBox.Cancel).setText("Отмена")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        ok = bool(dialog.exec())
        return combo.currentText(), ok

    def _make_popup_dialog(self) -> QDialog:
        dialog = QDialog(self)
        dialog.setWindowTitle(APP_NAME)
        dialog.setModal(True)
        dialog.setMinimumSize(POPUP_MIN_WIDTH, POPUP_MIN_HEIGHT)
        dialog.resize(POPUP_MIN_WIDTH, POPUP_MIN_HEIGHT)
        dialog.setStyleSheet(self.styleSheet() + POPUP_MESSAGE_STYLE)
        return dialog

    @staticmethod
    def _make_popup_layout(dialog: QDialog) -> QVBoxLayout:
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(14)
        return layout

    @staticmethod
    def _make_popup_label(message: str) -> QLabel:
        label = QLabel(message)
        label.setTextFormat(Qt.PlainText)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        return label

    def _ui_state(self) -> str:
        if self._model_loading:
            return "model_loading"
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
        return self._ui_state() != "idle"

    @Slot()
    def _start_or_resume(self) -> None:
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
        if self._listening:
            self.stop_listening()
            return
        if self._importing_media:
            self._request_stop_media_import()

    def _update_start_enabled(self) -> None:
        self._refresh_transport_state()

    def _refresh_transport_state(self) -> None:
        state = self._ui_state()
        has_dialog = self._active_dialog_id is not None
        idle = state == "idle"
        self.start_button.setEnabled(
            (idle and has_dialog) or state == "import_paused"
        )
        self.pause_button.setEnabled(state == "import_running")
        self.stop_button.setEnabled(state in {"listening", "import_running", "import_paused"})
        self.recognize_button.setEnabled(idle)
        self.new_dialog_button.setEnabled(idle)
        self.rename_dialog_button.setEnabled(idle and has_dialog)
        self.delete_dialog_button.setEnabled(idle and has_dialog)
        self._refresh_export_controls(idle, has_dialog)
        self.model_combo.setEnabled(idle)
        self.settings_button.setEnabled(idle)
        self.rename_speaker_button.setEnabled(idle)
        self.merge_speakers_button.setEnabled(idle)
        self.delete_speaker_button.setEnabled(idle)
        self.refresh_speakers_button.setEnabled(not self._model_loading)
        if state == "import_paused":
            self.start_button.setToolTip("Продолжить распознавание файла")
        elif idle:
            self.start_button.setToolTip("Начать live-запись")
        elif state == "model_loading":
            self.start_button.setToolTip("Модель загружается")
        else:
            self.start_button.setToolTip("Start недоступен во время текущей операции")

    @Slot()
    def _open_settings_dialog(self) -> None:
        if self._is_busy():
            self._show_info("Настройки можно менять только когда запись и импорт остановлены.")
            return

        dialog = QDialog(self)
        dialog.setWindowTitle("Настройки")
        dialog.setModal(True)
        dialog.setMinimumSize(620, 420)
        dialog.resize(680, 460)
        dialog.setStyleSheet(self.styleSheet())

        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(14)

        title = QLabel("Настройки транскрибации")
        title.setObjectName("sectionTitle")
        layout.addWidget(title)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignLeft)
        form.setFormAlignment(Qt.AlignTop)
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(12)

        model_combo = QComboBox()
        model_combo.addItems(list(MODEL_CHOICES))
        model_combo.setCurrentText(self.transcription_settings.model_size)

        device_combo = QComboBox()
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
        workers_spin.setRange(1, cpu_worker_limit())
        initial_recommended = self._settings_recommended_workers(
            self.transcription_settings.model_size,
            self._whisper_runtime,
        )
        workers_spin.setValue(
            self.transcription_settings.worker_limit or initial_recommended
        )

        runtime_value = QLabel("")
        runtime_value.setObjectName("settingsHint")
        recommendation_value = QLabel("")
        recommendation_value.setObjectName("settingsHint")
        memory_value = QLabel("")
        memory_value.setObjectName("settingsHint")
        warning_value = QLabel("")
        warning_value.setObjectName("settingsWarning")
        warning_value.setWordWrap(True)

        form.addRow("Модель", model_combo)
        form.addRow("Устройство", device_combo)
        form.addRow("Процессы", workers_spin)
        form.addRow("Backend", runtime_value)
        form.addRow("Расчёт", recommendation_value)
        form.addRow("Память", memory_value)
        form.addRow("", warning_value)
        layout.addLayout(form)

        hint = QLabel(
            "Авто выбирает самый мощный доступный CUDA GPU, иначе CPU. "
            "AMD/Intel GPU показаны только диагностически и пока не используются."
        )
        hint.setObjectName("settingsHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        buttons = QDialogButtonBox(QDialogButtonBox.Apply | QDialogButtonBox.Cancel)
        apply_button = buttons.button(QDialogButtonBox.Apply)
        apply_button.setText("Применить")
        buttons.button(QDialogButtonBox.Cancel).setText("Отмена")
        layout.addWidget(buttons)

        def selected_device_choice():
            choice_id = device_combo.currentData()
            return choices_by_id.get(str(choice_id))

        def selected_runtime() -> WhisperRuntime:
            choice = selected_device_choice()
            if choice is None or choice.device_mode == "auto":
                return resolve_whisper_runtime(model_combo.currentText(), DEVICE_AUTO)
            if choice.device_mode == "cpu":
                return resolve_whisper_runtime(model_combo.currentText(), DEVICE_CPU)
            if choice.device_mode == "cuda":
                return resolve_whisper_runtime(
                    model_combo.currentText(),
                    DEVICE_CUDA,
                    choice.device_index,
                )
            return WhisperRuntime(reason="Unsupported device selected")

        def refresh_preview(reset_workers: bool = False) -> None:
            runtime = selected_runtime()
            model = model_combo.currentText()
            recommended = self._settings_recommended_workers(model, runtime)
            if reset_workers:
                workers_spin.blockSignals(True)
                workers_spin.setValue(recommended)
                workers_spin.blockSignals(False)
            chosen = workers_spin.value()
            effective = self._transcription_worker_count(model, runtime, chosen)
            runtime_value.setText(runtime.label)
            runtime_value.setToolTip(runtime.reason)
            recommendation_value.setText(
                f"рекомендуется {recommended} · будет использовано {effective}"
            )
            memory_value.setText(
                f"примерно {self._format_size_mb(transcription_model_memory_mb(model) * chosen)} RAM "
                f"при {chosen} процессах"
            )
            if chosen > recommended:
                warning_value.setText(
                    "Вы выбрали больше процессов, чем рекомендует RAM guard. "
                    f"Обычный запуск будет ограничен до {effective}; "
                    "при небезопасном режиме возможен OOM."
                )
            else:
                warning_value.setText("")

        model_combo.currentTextChanged.connect(lambda *_: refresh_preview(True))
        device_combo.currentIndexChanged.connect(lambda *_: refresh_preview(True))
        workers_spin.valueChanged.connect(lambda *_: refresh_preview(False))
        refresh_preview(False)

        def apply_settings() -> None:
            if self._is_busy():
                self._show_info("Остановите текущую операцию перед применением настроек.")
                return
            choice = selected_device_choice()
            if choice is None or not choice.enabled:
                self._show_warning("Выбранное устройство не поддерживается.")
                return
            runtime = selected_runtime()
            model = model_combo.currentText()
            recommended = self._settings_recommended_workers(model, runtime)
            if workers_spin.value() > recommended and not self._confirm(
                "Выбранное количество процессов выше безопасной рекомендации.\n"
                "Это может привести к нехватке памяти при тяжёлых моделях.\n"
                "Применить настройки?"
            ):
                return
            settings = TranscriptionSettings(
                model_size=model,
                device_mode=choice.device_mode,
                device_index=choice.device_index,
                worker_limit=workers_spin.value(),
            ).normalized()
            old_key = self._model_key(
                self.transcription_settings.model_size,
                self._whisper_runtime,
            )
            self._apply_transcription_settings(settings)
            runtime = self._runtime_for_model(settings.model_size)
            new_key = self._model_key(settings.model_size, runtime)
            preload_now = (
                new_key != old_key
                and new_key not in self._preloaded_model_keys
                and self._confirm_model_load(
                    settings.model_size,
                    runtime,
                    "предварительной подготовки модели",
                )
            )
            dialog.accept()
            if preload_now:
                QTimer.singleShot(
                    0,
                    lambda model=settings.model_size, runtime=runtime, key=new_key: (
                        self._begin_model_load(model, runtime, key)
                    ),
                )

        buttons.rejected.connect(dialog.reject)
        apply_button.clicked.connect(apply_settings)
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

    def _refresh_export_controls(self, idle: bool, has_dialog: bool) -> None:
        active_dialog = self._active_dialog_summary()
        if active_dialog is None:
            self.export_dialog_label.setText("Выберите диалог для экспорта")
        else:
            self.export_dialog_label.setText(f"Диалог: {active_dialog.title}")
        has_formats = bool(self._selected_export_formats())
        self.export_save_button.setEnabled(idle and has_dialog and has_formats)
        self.export_time_combo.setEnabled(idle)
        self.export_speaker_combo.setEnabled(idle)
        for checkbox in self.export_format_checkboxes.values():
            checkbox.setEnabled(idle)

    @Slot()
    def _export_active_dialog(self) -> None:
        if self._is_busy():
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
        selected_dir = QFileDialog.getExistingDirectory(self, "Куда сохранить чат", "")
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

    def _settings_device_id(self, settings: TranscriptionSettings) -> str:
        if settings.device_mode == DEVICE_CPU:
            return "cpu"
        if settings.device_mode == DEVICE_CUDA and settings.device_index is not None:
            return f"cuda:{settings.device_index}"
        return "auto"

    def _settings_device_label(self, settings: TranscriptionSettings) -> str:
        if settings.device_mode == DEVICE_CPU:
            return "CPU"
        if settings.device_mode == DEVICE_CUDA:
            index = 0 if settings.device_index is None else settings.device_index
            return f"CUDA {index}"
        return "Авто"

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
        old_key = self._model_key(
            self.transcription_settings.model_size,
            self._whisper_runtime,
        )
        self.transcription_settings = settings
        save_transcription_settings(settings)
        self.model_combo.blockSignals(True)
        self.model_combo.setCurrentText(settings.model_size)
        self.model_combo.blockSignals(False)
        self._refresh_whisper_runtime(settings.model_size)
        self._refresh_media_import_worker_limit(settings.model_size)
        new_key = self._model_key(settings.model_size, self._whisper_runtime)
        if new_key != old_key:
            self._preloaded_model_keys.clear()
        self.transcription.stop(wait=False)
        self.media_import.stop(wait=False)
        self.transcription = self._new_transcription_service(settings.model_size)
        self.media_import = self._new_media_import_service(settings.model_size)
        self._refresh_settings_summary()
        self._refresh_transport_state()
        if new_key != old_key:
            self._set_status(
                f"Выбрана модель {settings.model_size}; "
                "скачивание начнётся при Start/Распознать"
            )
            self.processing_progress.setRange(0, 100)
            self.processing_progress.setValue(0)
            self.processing_progress.setFormat(
                f"Модель {settings.model_size}: ещё не загружалась"
            )
        else:
            self._set_status("Настройки применены")

    def _refresh_settings_summary(self) -> None:
        if not hasattr(self, "settings_summary_label"):
            return
        model = self.transcription_settings.model_size
        runtime = self._runtime_for_model(model)
        workers = self._effective_worker_count(model, runtime)
        text = (
            f"{model} · {self._settings_device_label(self.transcription_settings)} "
            f"· {runtime.label} · workers {workers}"
        )
        self.settings_summary_label.setText(text)
        self.settings_summary_label.setToolTip(
            f"{runtime.reason}\nWorker limit: "
            f"{self.transcription_settings.worker_limit or 'auto'}"
        )
        self.runtime_label.setText(runtime.label)
        self.runtime_label.setToolTip(runtime.reason)

    def _make_meter(self, label: str, object_name: str):
        meter = QProgressBar()
        meter.setObjectName(object_name)
        meter.setRange(0, 100)
        meter.setValue(0)
        meter.setFormat(f"{label}: idle")
        return meter

    def _refresh_activity_bars(self) -> None:
        self._update_meter("self", self.input_meter, "Input")
        self._update_meter("remote", self.output_meter, "Output")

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
            meter.setFormat(f"{label}: idle")
            return

        if any(update.is_voice for update in updates):
            meter.setValue(0)
            confidence = max(update.speech_probability for update in updates)
            meter.setFormat(f"{label}: voice {round(confidence * 100)}%")
            return

        recording_updates = [update for update in updates if update.recording]
        if not recording_updates:
            max_level = max(update.rms_level for update in updates)
            max_confidence = max(update.speech_probability for update in updates)
            meter.setValue(max(0, min(100, round(max_level * 100))))
            meter.setFormat(
                f"{label}: listening {round(max_level * 100)}% / speech {round(max_confidence * 100)}%"
            )
            return

        progress = max(update.progress_percent for update in recording_updates)
        meter.setValue(progress)
        meter.setFormat(f"{label}: silence {progress}%")

    def _load_speakers(self) -> None:
        speakers = self.repository.list_speakers()
        self.speakers_table.setRowCount(len(speakers))
        for row_index, speaker in enumerate(speakers):
            values = [
                str(speaker.id),
                speaker.display_name,
                speaker.canonical_display_name,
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
        if self._is_busy():
            self._show_info("Остановите текущую операцию перед созданием диалога.")
            return
        title, ok = self._get_text(
            "Название диалога:",
            text=f"Созвон {datetime.now().strftime('%d.%m %H:%M')}",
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
        )

    def _create_file_import_after_model(self, root: Path) -> None:
        try:
            recognized_at = datetime.now()
            dialog = self.repository.create_dialog(
                recognition_dialog_title(root.stem, recognized_at)
            )
            items = [MediaImportQueueItem(root, Path(root.name), dialog.id)]
            self._start_media_import(items, single_dialog=False, select_dialog_id=dialog.id)
        except Exception as exc:
            self._show_warning(str(exc))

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
                    MediaImportQueueItem(file, file.relative_to(root), dialog.id)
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
                items.append(MediaImportQueueItem(file, relative_path, dialog.id))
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
        self._runtime_for_model(self.model_combo.currentText())
        self._refresh_media_import_worker_limit(self.model_combo.currentText())
        self._media_import_warmed_turn_slots = 0
        self._media_import_completed_weight = 0.0
        self._media_import_total_weight = sum(
            self._media_item_weight(item) for item in prepared_items
        )
        self._media_import_item_by_job.clear()
        self._media_turn_queue = []
        self._media_active_turns = {}
        self._media_telemetry_by_job.clear()
        self._import_paused = False
        self._import_stop_requested = False
        self._media_import_pause_reason = None
        self._media_import_stop_reason = None
        self._importing_media = True
        self.media_import_progress.show()
        self._update_media_import_progress("анализ голосов")
        self._load_dialogs(select_dialog_id=select_dialog_id, load_chat=True)
        self._refresh_transport_state()
        logger.info(
            "media import resources model=%s runtime=%s reason=%s cpu_count=%s available_memory_mb=%s workers=%s unsafe=%s files=%s",
            self.model_combo.currentText(),
            self._whisper_runtime.label,
            self._whisper_runtime.reason,
            os.cpu_count(),
            available_memory_mb(),
            self._media_import_max_inflight_turns,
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
            f"· {self._whisper_runtime.label} "
            f"· workers {self._media_import_max_inflight_turns} · RAM guard"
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
        self._drain_processing_events()
        item, analysis = payload
        self._media_import_warnings.extend(analysis.warnings)
        if self._import_stop_requested:
            self._finish_media_import(stopped=True)
            return
        if item.job_id is None:
            self._media_import_done_count += 1
            self._submit_next_media_file()
            return
        turns = self._coalesce_speaker_turns(item.job_id, analysis.turns)
        self._media_current_duration_seconds = max(0.0, analysis.duration_seconds)
        self._media_current_turn_total = len(turns)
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
        self._update_media_import_progress(
            "транскрибация",
            f"{item.relative_path.name} · turn 0/{len(turns)}",
        )
        self._submit_media_turns()

    def _coalesce_speaker_turns(
        self,
        job_id: str,
        turns: list[SpeakerTurn],
    ) -> list[SpeakerTurn]:
        if job_id not in self._job_speaker_assignments:
            cluster_results = turns_to_assignment_results(turns)
            self._job_speaker_assignments[job_id] = (
                self.repository.assign_speaker_clusters(
                    cluster_results,
                    dialog_id=self._job_dialog_ids.get(job_id),
                )
                if cluster_results
                else {}
            )
        if len(turns) <= 1:
            return turns
        assignments = self._job_speaker_assignments.get(job_id, {})
        dialog_id = self._job_dialog_ids.get(job_id)
        return SpeakerTurnCoalescer().coalesce(
            turns,
            cluster_assignments=assignments,
            speaker_profile_scores=lambda vector: self.repository.score_voiceprint_against_speakers(
                vector,
                dialog_id=dialog_id,
            ),
        )

    def _submit_media_turns(self) -> None:
        if self._import_stop_requested:
            if not self._media_active_turns:
                self._finish_media_import(stopped=True)
            return
        if self._import_paused:
            self._set_status(self._media_import_pause_reason or "Импорт на паузе")
            self._refresh_transport_state()
            return
        while (
            self._media_turn_queue
            and len(self._media_active_turns) < self._media_import_max_inflight_turns
        ):
            next_active_count = len(self._media_active_turns) + 1
            memory_block_reason = self._media_submit_memory_block_reason(
                next_active_count
            )
            if memory_block_reason:
                logger.warning(
                    "media import paused by memory guard reason=%s active=%s warmed=%s max=%s available_memory_mb=%s",
                    memory_block_reason,
                    len(self._media_active_turns),
                    self._media_import_warmed_turn_slots,
                    self._media_import_max_inflight_turns,
                    available_memory_mb(),
                )
                self._import_paused = True
                self._media_import_pause_reason = memory_block_reason
                self._set_status(memory_block_reason)
                self._refresh_transport_state()
                break
            turn_item = self._media_turn_queue.pop(0)
            item = turn_item.media_item
            if item.job_id is None:
                continue
            key = (item.job_id, turn_item.turn_index)
            self._media_active_turns[key] = turn_item
            try:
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
                if self._is_memory_pool_failure(exc):
                    self.signals.media_turn_failed.emit(
                        (key, self._memory_failure_message(exc), True)
                    )
                else:
                    self._media_active_turns.pop(key, None)
                    self.signals.media_import_failed.emit((item, str(exc)))
                return
            self._media_import_warmed_turn_slots = max(
                self._media_import_warmed_turn_slots,
                len(self._media_active_turns),
            )
            future.add_done_callback(
                lambda done, queue_key=key: self._on_media_turn_future_done(
                    done,
                    queue_key,
                )
            )
        self._refresh_processing_progress()

    def _on_media_turn_future_done(
        self,
        future: concurrent.futures.Future[TranscriptionResult],
        key: tuple[str, int],
    ) -> None:
        turn_item = self._media_active_turns.get(key)
        if turn_item is None:
            logger.info("ignoring orphan media turn future key=%s", key)
            return
        try:
            result = future.result()
        except Exception as exc:
            logger.exception("media turn failed key=%s", key)
            fatal = self._is_memory_pool_failure(exc)
            message = self._memory_failure_message(exc) if fatal else str(exc)
            self.signals.media_turn_failed.emit((key, message, fatal))
        else:
            self.signals.media_turn_ready.emit((key, result))

    @Slot(object)
    def _on_media_turn_ready(self, payload) -> None:  # type: ignore[no-untyped-def]
        key, result = payload
        turn_item = self._media_active_turns.pop(key, None)
        if turn_item is None:
            logger.info("ignoring orphan media turn result key=%s", key)
            return
        self._drain_processing_events()
        telemetry = self._media_telemetry_by_job.setdefault(
            key[0],
            MediaImportTelemetry(),
        )
        telemetry.completed_turns += 1
        if key not in self._inserted_turn_keys and result.text:
            event = TranscribedTurnResult(
                job_id=key[0],
                dialog_id=turn_item.media_item.dialog_id,
                result=result,
                file_index=turn_item.file_index,
                turn_index=turn_item.turn_index,
                total_turns=turn_item.total_turns,
            )
            self._handle_transcribed_turn(event)
        elif not result.text:
            telemetry.empty_turns += 1
        self._media_current_turn_done += 1
        self._update_media_turn_progress(turn_item)
        if self._import_stop_requested:
            if not self._media_active_turns:
                self._finish_media_import(stopped=True)
            return
        if self._media_current_turn_done >= self._media_current_turn_total:
            self._complete_current_media_file()
            return
        self._submit_media_turns()

    @Slot(object)
    def _on_media_turn_failed(self, payload) -> None:  # type: ignore[no-untyped-def]
        key, message, *rest = payload
        fatal = bool(rest[0]) if rest else False
        turn_item = self._media_active_turns.pop(key, None)
        if turn_item is None:
            logger.info("ignoring orphan media turn failure key=%s message=%s", key, message)
            return
        telemetry = self._media_telemetry_by_job.setdefault(
            key[0],
            MediaImportTelemetry(),
        )
        telemetry.completed_turns += 1
        telemetry.failed_turns += 1
        self._media_current_turn_done += 1
        self._media_import_warnings.append(
            f"{turn_item.media_item.relative_path.as_posix()} turn {turn_item.turn_index}: {message}"
        )
        self._update_media_turn_progress(turn_item)
        if fatal:
            logger.error(
                "media import stopping after fatal turn failure key=%s message=%s",
                key,
                message,
            )
            self._import_stop_requested = True
            self._media_turn_queue = []
            self._media_import_stop_reason = "Недостаточно памяти, импорт остановлен"
        if self._import_stop_requested:
            if not self._media_active_turns:
                self._finish_media_import(stopped=True)
            return
        if self._media_current_turn_done >= self._media_current_turn_total:
            self._complete_current_media_file()
            return
        self._submit_media_turns()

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
        try:
            self.repository.assign_residual_unknown_speakers(item.dialog_id)
        except Exception:
            logger.exception(
                "residual speaker repair failed dialog_id=%s job_id=%s",
                item.dialog_id,
                item.job_id,
            )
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
        if item.job_id is not None:
            self._finish_processing_job(item.job_id)
        self._media_turn_queue = []
        self._media_active_turns = {}
        self._media_import_current_item = None
        self._media_current_duration_seconds = 0.0
        self._media_current_turn_total = 0
        self._media_current_turn_done = 0
        self._load_dialogs(select_dialog_id=self._active_dialog_id, load_chat=False)
        self._load_speakers()
        self._submit_next_media_file()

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
        self._import_stop_requested = True
        self._import_paused = False
        self._media_import_pause_reason = None
        self._media_import_stop_reason = None
        self._media_import_queue = []
        self._media_turn_queue = []
        self._set_status("Останавливаю импорт")
        self._refresh_transport_state()
        if not self._media_active_turns:
            if (
                self._media_import_current_item is not None
                and self._media_current_turn_total == 0
            ):
                return
            self._finish_media_import(stopped=True)

    def _finish_media_import(self, stopped: bool = False) -> None:
        warnings = list(self._media_import_warnings)
        stop_reason = self._media_import_stop_reason
        self.media_import.stop(wait=False)
        self.media_import = self._new_media_import_service(self.model_combo.currentText())
        if self._importing_media and not self._listening:
            self.transcription.stop(wait=False)
            self.transcription = self._new_transcription_service(
                self.model_combo.currentText()
            )
            self._preloaded_model_keys.clear()
        self._clear_processing_jobs(kind="media_import")
        self._media_import_queue = []
        self._media_turn_queue = []
        self._media_active_turns = {}
        self._importing_media = False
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
        self.media_import_progress.setFormat(
            progress_text
        )
        self.media_import_progress.hide()
        if warnings and not stopped:
            shown = "\n".join(warnings[:8])
            extra = "" if len(warnings) <= 8 else f"\n...и еще {len(warnings) - 8}"
            self._show_warning(f"Импорт завершен с предупреждениями:\n{shown}{extra}")

    def _update_media_import_progress(
        self, stage: str, current_name: str | None = None
    ) -> None:
        if self._media_import_total <= 0:
            self.media_import_progress.setValue(0)
            self.media_import_progress.setFormat("Распознавание: idle")
            return
        progress = round(
            (self._media_import_done_count / self._media_import_total) * 100
        )
        progress = max(0, min(99, progress))
        current_index = min(self._media_import_done_count + 1, self._media_import_total)
        name = f" · {current_name}" if current_name else ""
        self.media_import_progress.setValue(progress)
        self.media_import_progress.setFormat(
            f"{stage} · {current_index}/{self._media_import_total}{name}"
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
    ) -> None:
        model = self.model_combo.currentText()
        runtime = self._runtime_for_model(model)
        key = self._model_key(model, runtime)
        if key in self._preloaded_model_keys:
            after_load()
            return
        if not self._confirm_model_load(model, runtime, operation_label):
            return
        self._pending_after_model_load = after_load
        self._begin_model_load(model, runtime, key)

    def _confirm_model_load(
        self,
        model: str,
        runtime: WhisperRuntime,
        operation_label: str,
    ) -> bool:
        download_mb = transcription_model_download_mb(model)
        memory_mb = transcription_model_memory_mb(model)
        workers = self._effective_worker_count(model, runtime)
        message = (
            f"Для {operation_label} будет загружена модель «{model}».\n\n"
            f"Примерный размер скачивания: {self._format_size_mb(download_mb)}.\n"
            f"Примерное потребление памяти на worker: {self._format_size_mb(memory_mb)}.\n"
            f"Backend: {runtime.label}.\n"
            f"Процессы: {workers}.\n\n"
            "Если модель уже есть в локальном кэше, скачивание не повторится, "
            "но загрузка в память всё равно может занять время.\n"
            "Во время загрузки пользоваться программой не получится."
        )
        return self._confirm(message)

    def _begin_model_load(
        self,
        model: str,
        runtime: WhisperRuntime,
        key: tuple[str, str, str, int],
    ) -> None:
        self._model_loading = True
        self._model_load_key = key
        self._model_load_started_at = time.monotonic()
        self._model_load_model = model
        self._model_load_runtime_label = runtime.label
        self._model_load_stage = "checking"
        self._model_load_downloaded_bytes = None
        self._model_load_total_bytes = None
        self._model_load_detail = ""
        self.processing_progress.setRange(0, 0)
        self.processing_progress.setFormat(
            f"Скачивание/загрузка модели: {model} · {runtime.label}"
        )
        self.processing_detail_label.show()
        self._refresh_model_load_status()
        self.model_load_timer.start()
        self._refresh_transport_state()
        try:
            self.transcription.stop(wait=False)
            self._preloaded_model_keys.clear()
            self.transcription = self._new_transcription_service(model)
            future = self.transcription.submit_model_preload()
        except Exception as exc:
            logger.exception("failed to submit model preload")
            self._finish_model_load_failed(str(exc))
            return
        future.add_done_callback(
            lambda done, expected_key=key: self._on_model_load_future_done(
                done,
                expected_key,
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
        stage_label = self._model_load_stage_label(self._model_load_stage)
        self._set_status(f"{stage_label} {model} · {elapsed}")
        self.setWindowTitle(f"{APP_NAME} · {stage_label.lower()} {model} · {elapsed}")
        if self._model_load_stage not in {"downloading", "downloaded", "cached"}:
            self.processing_progress.setRange(0, 0)
            self.processing_progress.setFormat(f"{stage_label}: {model} · {elapsed}")
        detail = self._model_load_detail or (
            f"Модель {model} готовится для {runtime_label}. "
            "Если её нет в локальном кэше, сейчас идёт скачивание; "
            "после скачивания faster-whisper загрузит модель в память."
        )
        if elapsed_seconds >= 180:
            detail += (
                " Загрузка дольше 3 минут: для turbo/large это возможно на медленной сети "
                "или при первом запуске."
            )
        if elapsed_seconds >= 600:
            detail += (
                " Уже больше 10 минут: проверьте терминал на ошибки HuggingFace/сети "
                "или свободную память."
            )
        self.processing_detail_label.setText(detail)

    def _handle_model_load_progress(self, event: ModelLoadProgress) -> None:
        if not self._model_loading:
            return
        self._model_load_stage = event.stage
        self._model_load_model = event.model_size
        self._model_load_downloaded_bytes = event.downloaded_bytes
        self._model_load_total_bytes = event.total_bytes
        stage_label = self._model_load_stage_label(event.stage)
        if event.stage == "downloading" and event.total_bytes:
            percent = event.percent or 0
            self.processing_progress.setRange(0, 100)
            self.processing_progress.setValue(percent)
            self.processing_progress.setFormat(
                f"Скачивание {event.model_size}: {percent}%"
            )
            self._model_load_detail = (
                f"{self._format_bytes(event.downloaded_bytes or 0)} / "
                f"{self._format_bytes(event.total_bytes)} скачано. "
                f"{event.detail or ''}"
            ).strip()
        elif event.stage in {"downloaded", "cached"}:
            self.processing_progress.setRange(0, 100)
            self.processing_progress.setValue(100)
            self.processing_progress.setFormat(f"{stage_label}: {event.model_size}")
            if event.total_bytes:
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
            self.processing_progress.setFormat(f"Загрузка в память: {event.model_size}")
            self._model_load_detail = (
                event.detail or "Модель скачана, faster-whisper загружает её в память."
            )
        else:
            self.processing_progress.setRange(0, 0)
            self.processing_progress.setFormat(f"{stage_label}: {event.model_size}")
            self._model_load_detail = event.detail or ""
        self._refresh_model_load_status()

    @staticmethod
    def _model_load_stage_label(stage: str) -> str:
        labels = {
            "checking": "Проверка кэша",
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
    ) -> None:
        try:
            runtime = future.result()
        except Exception as exc:
            logger.exception("model preload failed key=%s", expected_key)
            self.signals.model_load_failed.emit(str(exc))
            return
        self.signals.model_load_ready.emit((expected_key, runtime))

    @Slot(object)
    def _on_model_load_ready(self, payload) -> None:  # type: ignore[no-untyped-def]
        expected_key, runtime = payload
        model = self.model_combo.currentText()
        current_runtime = self._whisper_runtime
        current_key = self._model_key(model, current_runtime)
        if self._model_key(model, runtime) == current_key:
            runtime = current_runtime
        self._whisper_runtime = runtime
        self._whisper_runtime_model = model
        self.runtime_label.setText(runtime.label)
        self.runtime_label.setToolTip(runtime.reason)
        self.transcription.device = runtime.device
        self.transcription.compute_type = runtime.compute_type
        self.transcription.device_index = runtime.device_index
        self.transcription.runtime = runtime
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
        if action is None:
            self._set_status(f"Модель {model} готова")
            return
        if action is not None:
            try:
                action()
            except Exception as exc:
                logger.exception("post model-load action failed")
                self._show_warning(str(exc))

    @Slot(str)
    def _on_model_load_failed(self, message: str) -> None:
        self._finish_model_load_failed(message)

    def _finish_model_load_failed(self, message: str) -> None:
        self._finish_model_load_ui()
        self._pending_after_model_load = None
        self.transcription.stop(wait=False)
        self.transcription = self._new_transcription_service(self.model_combo.currentText())
        self._set_status("Ошибка загрузки модели")
        self._show_warning(f"Не удалось загрузить модель:\n{message}")

    def _finish_model_load_ui(self) -> None:
        self.model_load_timer.stop()
        self._model_loading = False
        self._model_load_key = None
        self._model_load_started_at = None
        self._model_load_model = ""
        self._model_load_runtime_label = ""
        self._model_load_stage = ""
        self._model_load_downloaded_bytes = None
        self._model_load_total_bytes = None
        self._model_load_detail = ""
        self.setWindowTitle(APP_NAME)
        self.processing_progress.setRange(0, 100)
        self.processing_progress.setValue(0)
        self.processing_progress.setFormat("Обработка: idle")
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
        if self._whisper_runtime_model != model:
            self._refresh_whisper_runtime(model)
        return self._whisper_runtime

    def _refresh_whisper_runtime(self, model_size: str | None = None) -> None:
        model = model_size or self.model_combo.currentText()
        self._whisper_runtime = self._resolve_runtime_for_settings(model)
        self._whisper_runtime_model = model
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
            "Недостаточно памяти для нового worker: "
            f"{model_size} требует примерно {required} MB свободной RAM, "
            f"доступно {available} MB. Освободите память и нажмите Start."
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

    @Slot()
    def _drain_processing_events(self) -> None:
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

    def _handle_processing_event(self, event: object) -> None:
        if isinstance(event, ModelLoadProgress):
            self._handle_model_load_progress(event)
            return
        if isinstance(event, ProcessingProgress):
            self._processing_jobs[event.job_id] = event
            if event.kind == "media_import":
                self._update_media_import_progress_from_event(event)
            return
        if isinstance(event, SpeakerAssignmentPlan):
            if event.job_id not in self._job_speaker_assignments:
                self._job_speaker_assignments[event.job_id] = (
                    self.repository.assign_speaker_clusters(
                        event.cluster_results,
                        dialog_id=event.dialog_id,
                    )
                )
            for pending in self._pending_turn_results.pop(event.job_id, []):
                self._handle_transcribed_turn(pending)
            self._load_speakers()
            return
        if isinstance(event, TranscribedTurnResult):
            self._handle_transcribed_turn(event)

    def _handle_transcribed_turn(self, event: TranscribedTurnResult) -> None:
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
        if not event.result.text:
            self._inserted_turn_keys.add(key)
            return
        speaker_id = event.result.assigned_speaker_id
        if event.result.local_cluster_id is not None:
            speaker_id = self._job_speaker_assignments.get(event.job_id, {}).get(
                event.result.local_cluster_id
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
            )
        except Exception as exc:
            logger.exception(
                "failed to insert transcribed turn job_id=%s turn=%s",
                event.job_id,
                event.turn_index,
            )
            self._mark_job_failed(event.job_id, str(exc))
            self._show_warning(str(exc))
            return
        self._inserted_turn_keys.add(key)
        telemetry = self._media_telemetry_by_job.get(event.job_id)
        if telemetry is not None:
            telemetry.saved_turns += 1
        if event.dialog_id == self._active_dialog_id:
            self.chat.append(utterance)
            self._append_bubble(utterance)
            self._scroll_to_bottom()
        self._load_dialogs(select_dialog_id=self._active_dialog_id, load_chat=False)
        self._load_speakers()
        self._set_status("Listening" if self._listening else "Импорт идет")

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
            f"{self._stage_label(progress.stage)} · "
            f"{current_index}/{self._media_import_total} · {name}{detail}"
        )

    def _finish_processing_job(self, job_id: str) -> None:
        self._processing_jobs.pop(job_id, None)
        self._job_dialog_ids.pop(job_id, None)
        self._job_sources.pop(job_id, None)
        self._job_speaker_assignments.pop(job_id, None)
        self._pending_turn_results.pop(job_id, None)
        self._media_import_item_by_job.pop(job_id, None)
        self._media_telemetry_by_job.pop(job_id, None)
        self._inserted_turn_keys = {
            key for key in self._inserted_turn_keys if key[0] != job_id
        }
        self._live_turn_total_by_job.pop(job_id, None)
        self._live_turn_done_by_job.pop(job_id, None)
        self._live_active_turns = {
            key for key in self._live_active_turns if key[0] != job_id
        }
        self.repository.cleanup_orphan_default_speakers()
        self._refresh_processing_progress()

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
            self._pending_turn_results.pop(job_id, None)
            self._media_import_item_by_job.pop(job_id, None)
            self._media_telemetry_by_job.pop(job_id, None)
            self._inserted_turn_keys = {
                key for key in self._inserted_turn_keys if key[0] != job_id
            }
            self._live_turn_total_by_job.pop(job_id, None)
            self._live_turn_done_by_job.pop(job_id, None)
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
        self.repository.cleanup_orphan_default_speakers()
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
            self.processing_progress.setFormat("Обработка: idle")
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
        self.processing_progress.setFormat(
            f"Обработка: {self._stage_label(selected.stage)} {value}%"
            f" · {selected.label}{detail}{queue_text}"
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
        bubble = Bubble(utterance)
        if alignment_for_source(utterance.source) == "right":
            row_layout.addStretch(1)
            row_layout.addWidget(bubble)
        else:
            row_layout.addWidget(bubble)
            row_layout.addStretch(1)
        self.chat_layout.insertWidget(self.chat_layout.count() - 1, row)
        self._chat_bubbles_by_utterance_id[utterance.id] = bubble
        self._chat_rows_by_utterance_id[utterance.id] = row
        if refresh_search and self._chat_search_query:
            self._rebuild_chat_search(reset_index=False)

    def _scroll_to_bottom(self) -> None:
        bar = self.scroll_area.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _new_transcription_service(self, model_size: str) -> TranscriptionService:
        runtime = self._runtime_for_model(model_size)
        return TranscriptionService(
            model_size=model_size,
            runtime=runtime,
            max_workers=self._transcription_worker_count(
                model_size,
                runtime,
                self.transcription_settings.worker_limit,
            ),
        )

    def _new_media_import_service(self, model_size: str) -> MediaImportService:
        runtime = self._runtime_for_model(model_size)
        return MediaImportService(
            model_size=model_size,
            runtime=runtime,
        )

    def closeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        self.audio_backend.stop()
        self.transcription.stop(wait=False)
        self.media_import.stop(wait=False)
        self.repository.close()
        super().closeEvent(event)


def run() -> int:
    app = QApplication([])
    repository = TranscriptRepository()
    window = MainWindow(repository=repository, audio_backend=LinuxPulseAudioBackend())
    window.show()
    return app.exec()
