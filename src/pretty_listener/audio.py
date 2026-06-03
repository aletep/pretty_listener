from __future__ import annotations

import select
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Callable, Protocol

from .config import CHANNELS, DEVICE_RECONCILE_SECONDS, FRAME_MS, SAMPLE_RATE
from .models import ActivityUpdate, AudioBatch, Source
from .segmentation import AudioSegmenter, SegmenterConfig

BatchCallback = Callable[[AudioBatch], None]
ActivityCallback = Callable[[ActivityUpdate], None]
StatusCallback = Callable[[str], None]
EVENT_RECONCILE_DELAY_SECONDS = 0.25


class AudioBackend(Protocol):
    def list_devices(self) -> list[str]:
        ...

    def start(
        self,
        on_batch: BatchCallback,
        on_status: StatusCallback | None = None,
        on_activity: ActivityCallback | None = None,
    ) -> None:
        ...

    def stop(self) -> None:
        ...


@dataclass(frozen=True)
class PulseAudioSource:
    index: int
    name: str
    driver: str
    sample_spec: str
    state: str


@dataclass(frozen=True)
class CaptureDevice:
    name: str
    source: Source


@dataclass(frozen=True)
class ReconciliationPlan:
    start: set[str]
    stop: set[str]
    keep: set[str]


def parse_pulseaudio_sources(output: str) -> list[PulseAudioSource]:
    sources: list[PulseAudioSource] = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split("\t")
        if len(parts) < 5:
            continue
        try:
            index = int(parts[0])
        except ValueError:
            continue
        sources.append(
            PulseAudioSource(
                index=index,
                name=parts[1],
                driver=parts[2],
                sample_spec=parts[3],
                state=parts[4],
            )
        )
    return sources


def build_capture_devices(sources: list[PulseAudioSource]) -> dict[str, CaptureDevice]:
    devices: dict[str, CaptureDevice] = {}
    for pulse_source in sources:
        source: Source = "remote" if pulse_source.name.endswith(".monitor") else "self"
        devices[pulse_source.name] = CaptureDevice(
            name=pulse_source.name,
            source=source,
        )
    return devices


def diff_worker_sets(current: set[str], desired: set[str]) -> ReconciliationPlan:
    return ReconciliationPlan(
        start=desired - current,
        stop=current - desired,
        keep=current & desired,
    )


class CaptureWorker:
    def __init__(
        self,
        device: CaptureDevice,
        sample_rate: int,
        channels: int,
        frame_ms: int,
        on_batch: BatchCallback,
        on_activity: ActivityCallback | None,
        on_status: StatusCallback | None,
    ) -> None:
        self.device = device
        self.sample_rate = sample_rate
        self.channels = channels
        self.frame_ms = frame_ms
        self._on_batch = on_batch
        self._on_activity = on_activity
        self._on_status = on_status
        self._stop_event = threading.Event()
        self._process: subprocess.Popen[bytes] | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        config = SegmenterConfig(sample_rate=self.sample_rate, frame_ms=self.frame_ms)
        segmenter = AudioSegmenter(
            source=self.device.source,
            device_name=self.device.name,
            config=config,
        )
        if segmenter.detector_warning:
            self._emit_status(segmenter.detector_warning)
        command = [
            "parec",
            "--device",
            self.device.name,
            "--format=s16le",
            "--rate",
            str(self.sample_rate),
            "--channels",
            str(self.channels),
            "--raw",
        ]
        self._process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self._thread = threading.Thread(
            target=self._read_stream,
            name=f"pretty-listener-{self.device.source}-{self.device.name}",
            args=(segmenter,),
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._process is not None and self._process.poll() is None:
            self._process.terminate()
        if self._thread is not None:
            self._thread.join(timeout=2)
        if self._process is not None and self._process.poll() is None:
            self._process.kill()
        self._thread = None
        self._process = None

    def _read_stream(self, segmenter: AudioSegmenter) -> None:
        process = self._process
        if process is None or process.stdout is None:
            return
        frame_bytes = segmenter.frame_bytes
        frame_started_at = time.time()
        while not self._stop_event.is_set():
            frame = process.stdout.read(frame_bytes)
            if not frame:
                break
            if len(frame) < frame_bytes:
                continue
            try:
                batch = segmenter.process_frame(frame, frame_started_at)
            except Exception as exc:
                self._emit_status(f"{self.device.name}: capture frame error: {exc}")
                break

            if segmenter.last_activity is not None and self._on_activity is not None:
                self._on_activity(segmenter.last_activity)
            if batch is not None:
                self._on_batch(batch)
            frame_started_at += segmenter.config.frame_seconds

        batch = segmenter.flush()
        if batch is not None:
            self._on_batch(batch)
        if (
            not self._stop_event.is_set()
            and process.poll() not in (None, 0)
        ):
            self._emit_status(
                f"{self.device.name}: capture exited with code {process.returncode}"
            )

    def _emit_status(self, message: str) -> None:
        if self._on_status is not None:
            self._on_status(message)


class LinuxPulseAudioBackend:
    def __init__(
        self,
        sample_rate: int = SAMPLE_RATE,
        channels: int = CHANNELS,
        frame_ms: int = FRAME_MS,
        reconcile_seconds: float = DEVICE_RECONCILE_SECONDS,
    ) -> None:
        self.sample_rate = sample_rate
        self.channels = channels
        self.frame_ms = frame_ms
        self.reconcile_seconds = reconcile_seconds
        self._workers: dict[str, CaptureWorker] = {}
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._watcher_thread: threading.Thread | None = None
        self._subscribe_process: subprocess.Popen[str] | None = None
        self._on_batch: BatchCallback | None = None
        self._on_activity: ActivityCallback | None = None
        self._on_status: StatusCallback | None = None
        self._last_worker_summary: tuple[int, int] | None = None

    def list_devices(self) -> list[str]:
        return sorted(self._desired_devices().keys())

    def start(
        self,
        on_batch: BatchCallback,
        on_status: StatusCallback | None = None,
        on_activity: ActivityCallback | None = None,
    ) -> None:
        with self._lock:
            if self._watcher_thread is not None:
                return
            self._on_batch = on_batch
            self._on_status = on_status
            self._on_activity = on_activity
            self._last_worker_summary = None
            self._stop_event.clear()

        self._reconcile_once()
        self._watcher_thread = threading.Thread(
            target=self._watch_devices,
            name="pretty-listener-device-watch",
            daemon=True,
        )
        self._watcher_thread.start()
        self._emit_status("Listening to available audio devices")

    def stop(self) -> None:
        self._stop_event.set()
        if self._subscribe_process is not None and self._subscribe_process.poll() is None:
            self._subscribe_process.terminate()
        if self._watcher_thread is not None:
            self._watcher_thread.join(timeout=2)
        if self._subscribe_process is not None and self._subscribe_process.poll() is None:
            self._subscribe_process.kill()

        with self._lock:
            workers = list(self._workers.values())
            self._workers.clear()
            self._watcher_thread = None
            self._subscribe_process = None

        for worker in workers:
            worker.stop()
        self._emit_status("Stopped")

    def _watch_devices(self) -> None:
        stdout = None
        try:
            self._subscribe_process = subprocess.Popen(
                ["pactl", "subscribe"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            stdout = self._subscribe_process.stdout
        except Exception as exc:
            self._emit_status(f"Could not subscribe to PulseAudio events: {exc}")

        next_periodic_reconcile_at = time.monotonic() + self.reconcile_seconds
        event_reconcile_at: float | None = None
        while not self._stop_event.is_set():
            now = time.monotonic()
            deadlines = [next_periodic_reconcile_at]
            if event_reconcile_at is not None:
                deadlines.append(event_reconcile_at)
            timeout = max(0.0, min(deadlines) - now)

            if stdout is not None:
                try:
                    ready, _, _ = select.select([stdout], [], [], timeout)
                except (OSError, ValueError):
                    ready = []
                if ready:
                    line = stdout.readline()
                    if line and event_reconcile_at is None:
                        event_reconcile_at = time.monotonic() + EVENT_RECONCILE_DELAY_SECONDS
                    elif not line:
                        stdout = None
            else:
                self._stop_event.wait(timeout)

            now = time.monotonic()
            periodic_due = now >= next_periodic_reconcile_at
            event_due = event_reconcile_at is not None and now >= event_reconcile_at
            if periodic_due or event_due:
                self._reconcile_once()
                if periodic_due:
                    next_periodic_reconcile_at = now + self.reconcile_seconds
                if event_due:
                    event_reconcile_at = None

    def _reconcile_once(self) -> None:
        try:
            desired = self._desired_devices()
        except Exception as exc:
            self._emit_status(f"Could not list PulseAudio devices: {exc}")
            return

        with self._lock:
            plan = diff_worker_sets(set(self._workers), set(desired))
            workers_to_stop = [self._workers.pop(name) for name in sorted(plan.stop)]

        for worker in workers_to_stop:
            worker.stop()
            self._emit_status(f"Stopped capture: {worker.device.name}")

        for name in sorted(plan.start):
            device = desired[name]
            self._start_worker(device)

        with self._lock:
            self_count = sum(
                1 for worker in self._workers.values() if worker.device.source == "self"
            )
            remote_count = sum(
                1 for worker in self._workers.values() if worker.device.source == "remote"
            )
            summary = (self_count, remote_count)
            should_emit_summary = summary != self._last_worker_summary
            self._last_worker_summary = summary
        if should_emit_summary:
            self._emit_status(f"Listening: {self_count} inputs, {remote_count} outputs")

    def _start_worker(self, device: CaptureDevice) -> None:
        if self._on_batch is None:
            return
        worker = CaptureWorker(
            device=device,
            sample_rate=self.sample_rate,
            channels=self.channels,
            frame_ms=self.frame_ms,
            on_batch=self._on_batch,
            on_activity=self._on_activity,
            on_status=self._on_status,
        )
        try:
            worker.start()
        except Exception as exc:
            worker.stop()
            self._emit_status(f"Could not start {device.name}: {exc}")
            return
        with self._lock:
            self._workers[device.name] = worker
        self._emit_status(f"Started capture: {device.name}")

    def _desired_devices(self) -> dict[str, CaptureDevice]:
        output = self._run_text(["pactl", "list", "short", "sources"])
        return build_capture_devices(parse_pulseaudio_sources(output))

    def _emit_status(self, message: str) -> None:
        if self._on_status is not None:
            self._on_status(message)

    @staticmethod
    def _run_text(command: list[str]) -> str:
        return subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
        ).stdout
