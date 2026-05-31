from __future__ import annotations

import concurrent.futures
import time
from datetime import datetime
from pathlib import Path

from .audio import LinuxPulseAudioBackend
from .chat_model import ChatTranscript, alignment_for_source
from .config import (
    ACTIVITY_IDLE_SECONDS,
    APP_NAME,
    DEFAULT_COMPUTE_TYPE,
    DEFAULT_DEVICE,
    DEFAULT_MODEL_SIZE,
    TRANSCRIPTION_WORKERS,
    database_path,
)
from .models import ActivityUpdate, AudioBatch, Source, TranscriptionResult, Utterance
from .storage import TranscriptRepository
from .transcription import TranscriptionService


def _import_qt():
    try:
        from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot
        from PySide6.QtWidgets import (
            QApplication,
            QComboBox,
            QHBoxLayout,
            QLabel,
            QMainWindow,
            QMessageBox,
            QProgressBar,
            QPushButton,
            QScrollArea,
            QVBoxLayout,
            QWidget,
        )
    except ImportError as exc:
        raise RuntimeError(
            "Missing dependency 'PySide6'. Install the project dependencies first."
        ) from exc
    return {
        "QObject": QObject,
        "Qt": Qt,
        "QTimer": QTimer,
        "Signal": Signal,
        "Slot": Slot,
        "QApplication": QApplication,
        "QComboBox": QComboBox,
        "QHBoxLayout": QHBoxLayout,
        "QLabel": QLabel,
        "QMainWindow": QMainWindow,
        "QMessageBox": QMessageBox,
        "QProgressBar": QProgressBar,
        "QPushButton": QPushButton,
        "QScrollArea": QScrollArea,
        "QVBoxLayout": QVBoxLayout,
        "QWidget": QWidget,
    }


qt = _import_qt()
QObject = qt["QObject"]
Qt = qt["Qt"]
QTimer = qt["QTimer"]
Signal = qt["Signal"]
Slot = qt["Slot"]
QApplication = qt["QApplication"]
QComboBox = qt["QComboBox"]
QHBoxLayout = qt["QHBoxLayout"]
QLabel = qt["QLabel"]
QMainWindow = qt["QMainWindow"]
QMessageBox = qt["QMessageBox"]
QProgressBar = qt["QProgressBar"]
QPushButton = qt["QPushButton"]
QScrollArea = qt["QScrollArea"]
QVBoxLayout = qt["QVBoxLayout"]
QWidget = qt["QWidget"]


class AppSignals(QObject):
    batch_ready = Signal(object)
    activity_changed = Signal(object)
    transcription_ready = Signal(object)
    transcription_failed = Signal(str)
    status_changed = Signal(str)


class Bubble(QWidget):
    def __init__(self, utterance: Utterance) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(4)

        who = "Я" if utterance.source == "self" else "Собеседник"
        stamp = datetime.fromtimestamp(utterance.started_at).strftime("%H:%M:%S")
        language = f" · {utterance.language}" if utterance.language else ""

        meta = QLabel(f"{who} · {stamp}{language}")
        meta.setTextFormat(Qt.PlainText)
        meta.setObjectName("bubbleMeta")
        text = QLabel(utterance.text or "...")
        text.setTextFormat(Qt.PlainText)
        text.setWordWrap(True)
        text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        text.setObjectName("bubbleText")

        layout.addWidget(meta)
        layout.addWidget(text)
        self.setObjectName("selfBubble" if utterance.source == "self" else "remoteBubble")
        self.setMaximumWidth(560)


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
        self.transcription = self._new_transcription_service(DEFAULT_MODEL_SIZE)
        self._listening = False
        self._activity_by_device: dict[tuple[Source, str | None], ActivityUpdate] = {}

        self.setWindowTitle(APP_NAME)
        self.resize(900, 720)
        self._build_ui()
        self._connect_signals()
        self._load_history()

    def _build_ui(self) -> None:
        root = QWidget()
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(16, 12, 16, 16)
        root_layout.setSpacing(10)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.start_button = QPushButton("Start")
        self.stop_button = QPushButton("Stop")
        self.stop_button.setEnabled(False)
        self.model_combo = QComboBox()
        self.model_combo.addItems(["tiny", "base", "small", "medium"])
        self.model_combo.setCurrentText(DEFAULT_MODEL_SIZE)
        self.status_label = QLabel("Idle")
        self.status_label.setObjectName("statusLabel")

        toolbar.addWidget(self.start_button)
        toolbar.addWidget(self.stop_button)
        toolbar.addWidget(QLabel("Model"))
        toolbar.addWidget(self.model_combo)
        toolbar.addStretch(1)
        toolbar.addWidget(self.status_label)
        root_layout.addLayout(toolbar)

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
        root_layout.addLayout(meters)

        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setObjectName("chatScroll")
        self.chat_widget = QWidget()
        self.chat_layout = QVBoxLayout(self.chat_widget)
        self.chat_layout.setContentsMargins(8, 8, 8, 8)
        self.chat_layout.setSpacing(8)
        self.chat_layout.addStretch(1)
        self.scroll_area.setWidget(self.chat_widget)
        root_layout.addWidget(self.scroll_area, 1)

        self.setCentralWidget(root)
        self.setStyleSheet(
            """
            QMainWindow {
                background: #f6f7f9;
            }
            QPushButton {
                padding: 7px 14px;
                border: 1px solid #c8ccd2;
                border-radius: 6px;
                background: #ffffff;
            }
            QPushButton:disabled {
                color: #8c939d;
                background: #edf0f3;
            }
            QComboBox {
                padding: 6px 10px;
                border: 1px solid #c8ccd2;
                border-radius: 6px;
                background: #ffffff;
            }
            #statusLabel {
                color: #47515f;
            }
            QProgressBar {
                height: 14px;
                border: 1px solid #c8ccd2;
                border-radius: 7px;
                background: #eceff3;
                color: #36404f;
                font-size: 10px;
                text-align: center;
            }
            QProgressBar#inputMeter::chunk {
                border-radius: 6px;
                background: #2f7de1;
            }
            QProgressBar#outputMeter::chunk {
                border-radius: 6px;
                background: #df4b4b;
            }
            #meterDivider {
                background: #c8ccd2;
            }
            #chatScroll {
                border: 1px solid #d9dde3;
                border-radius: 8px;
                background: #ffffff;
            }
            #remoteBubble, #selfBubble {
                border-radius: 8px;
            }
            #remoteBubble {
                background: #eef2f6;
                border: 1px solid #d9e0e8;
            }
            #selfBubble {
                background: #dcf1e5;
                border: 1px solid #bfe2cd;
            }
            #bubbleMeta {
                color: #657080;
                font-size: 11px;
            }
            #bubbleText {
                color: #17202a;
                font-size: 14px;
            }
            """
        )

    def _connect_signals(self) -> None:
        self.start_button.clicked.connect(self.start_listening)
        self.stop_button.clicked.connect(self.stop_listening)
        self.model_combo.currentTextChanged.connect(self._model_changed)
        self.signals.batch_ready.connect(self._on_batch_ready)
        self.signals.activity_changed.connect(self._on_activity_changed)
        self.signals.transcription_ready.connect(self._on_transcription_ready)
        self.signals.transcription_failed.connect(self._on_transcription_failed)
        self.signals.status_changed.connect(self._set_status)
        self.activity_timer = QTimer(self)
        self.activity_timer.setInterval(250)
        self.activity_timer.timeout.connect(self._refresh_activity_bars)
        self.activity_timer.start()

    def _load_history(self) -> None:
        self.chat.load(self.repository.list_utterances())
        for utterance in self.chat.utterances:
            self._append_bubble(utterance)
        self._scroll_to_bottom()

    @Slot()
    def start_listening(self) -> None:
        if self._listening:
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
            QMessageBox.critical(self, APP_NAME, str(exc))
            self.transcription.stop(wait=False)
            return
        self._listening = True
        self.start_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.model_combo.setEnabled(False)
        self._set_status("Listening")

    @Slot()
    def stop_listening(self) -> None:
        if not self._listening:
            return
        self.audio_backend.stop()
        self.transcription.stop(wait=False)
        self.transcription = self._new_transcription_service(self.model_combo.currentText())
        self._listening = False
        self._activity_by_device.clear()
        self._refresh_activity_bars()
        self.start_button.setEnabled(True)
        self.stop_button.setEnabled(False)
        self.model_combo.setEnabled(True)
        self._set_status("Stopped")

    @Slot(str)
    def _model_changed(self, model_size: str) -> None:
        if self._listening:
            return
        self.transcription = self._new_transcription_service(model_size)

    @Slot(object)
    def _on_batch_ready(self, batch: AudioBatch) -> None:
        try:
            future = self.transcription.submit(batch)
        except Exception as exc:
            self.signals.transcription_failed.emit(str(exc))
            return
        future.add_done_callback(self._on_future_done)
        self._set_status("Transcribing")

    @Slot(object)
    def _on_activity_changed(self, activity: ActivityUpdate) -> None:
        self._activity_by_device[(activity.source, activity.device_name)] = activity
        self._refresh_activity_bars()

    def _on_future_done(
        self, future: concurrent.futures.Future[TranscriptionResult]
    ) -> None:
        try:
            result = future.result()
        except Exception as exc:
            self.signals.transcription_failed.emit(str(exc))
        else:
            self.signals.transcription_ready.emit(result)

    @Slot(object)
    def _on_transcription_ready(self, result: TranscriptionResult) -> None:
        if not result.text:
            self._set_status("Listening" if self._listening else "Idle")
            return
        utterance = self.repository.insert(result)
        self.chat.append(utterance)
        self._append_bubble(utterance)
        self._scroll_to_bottom()
        self._set_status("Listening" if self._listening else "Idle")

    @Slot(str)
    def _on_transcription_failed(self, message: str) -> None:
        self._set_status("Transcription error")
        QMessageBox.warning(self, APP_NAME, message)

    @Slot(str)
    def _set_status(self, message: str) -> None:
        self.status_label.setText(message)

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
            meter.setFormat(f"{label}: voice")
            return

        recording_updates = [update for update in updates if update.recording]
        if not recording_updates:
            max_level = max(update.rms_level for update in updates)
            meter.setValue(max(0, min(100, round(max_level * 100))))
            meter.setFormat(f"{label}: listening {round(max_level * 100)}%")
            return

        progress = max(update.progress_percent for update in recording_updates)
        meter.setValue(progress)
        meter.setFormat(f"{label}: silence {progress}%")

    def _append_bubble(self, utterance: Utterance) -> None:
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

    def _scroll_to_bottom(self) -> None:
        bar = self.scroll_area.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _new_transcription_service(self, model_size: str) -> TranscriptionService:
        return TranscriptionService(
            model_size=model_size,
            device=DEFAULT_DEVICE,
            compute_type=DEFAULT_COMPUTE_TYPE,
            max_workers=TRANSCRIPTION_WORKERS,
        )

    def closeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        self.audio_backend.stop()
        self.transcription.stop(wait=False)
        self.repository.close()
        super().closeEvent(event)


def run() -> int:
    app = QApplication([])
    repository = TranscriptRepository()
    window = MainWindow(repository=repository, audio_backend=LinuxPulseAudioBackend())
    window.show()
    return app.exec()
