from __future__ import annotations

import select
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Protocol

import numpy as np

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
    index: int | None = None
    backend_id: str | None = None
    sample_rate: int | None = None
    channels: int | None = None
    is_loopback: bool = False
    backend: str = "pulseaudio"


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


def worker_is_alive(worker: object) -> bool:
    is_alive = getattr(worker, "is_alive", None)
    if callable(is_alive):
        return bool(is_alive())
    return True


class UnsupportedAudioBackend:
    def __init__(self, platform_name: str) -> None:
        self.platform_name = platform_name

    def list_devices(self) -> list[str]:
        return []

    def start(
        self,
        on_batch: BatchCallback,
        on_status: StatusCallback | None = None,
        on_activity: ActivityCallback | None = None,
    ) -> None:
        message = f"Audio capture is not supported on this platform: {self.platform_name}"
        if on_status is not None:
            on_status(message)
        raise RuntimeError(message)

    def stop(self) -> None:
        return


def create_audio_backend(platform_name: str | None = None) -> AudioBackend:
    platform_value = platform_name or sys.platform
    if platform_value.startswith("linux"):
        return LinuxPulseAudioBackend()
    if platform_value.startswith("win"):
        return WindowsWasapiBackend()
    if platform_value == "darwin":
        from .audio_macos import MacOSAudioBackend

        return MacOSAudioBackend()
    return UnsupportedAudioBackend(platform_value)


class PcmFrameNormalizer:
    def __init__(
        self,
        input_sample_rate: int,
        input_channels: int,
        output_sample_rate: int = SAMPLE_RATE,
        frame_ms: int = FRAME_MS,
        input_format: str = "int16",
    ) -> None:
        self.input_sample_rate = max(1, int(input_sample_rate))
        self.input_channels = max(1, int(input_channels))
        self.output_sample_rate = max(1, int(output_sample_rate))
        self.frame_ms = frame_ms
        self.input_format = input_format
        self.frame_samples = int(self.output_sample_rate * self.frame_ms / 1000)
        self.frame_bytes = self.frame_samples * 2
        self._input_remainder = b""
        self._output_remainder = b""

    def feed(self, data: bytes) -> list[bytes]:
        if not data:
            return []

        sample_width = 4 if self.input_format == "float32" else 2
        input_frame_bytes = sample_width * self.input_channels
        raw = self._input_remainder + data
        complete_bytes = (len(raw) // input_frame_bytes) * input_frame_bytes
        if complete_bytes <= 0:
            self._input_remainder = raw
            return []

        payload = raw[:complete_bytes]
        self._input_remainder = raw[complete_bytes:]
        if self.input_format == "float32":
            samples = np.frombuffer(payload, dtype=np.float32)
            samples = np.clip(samples, -1.0, 1.0) * 32767.0
        else:
            samples = np.frombuffer(payload, dtype="<i2").astype(np.float32)

        if samples.size == 0:
            return []

        samples = samples.reshape((-1, self.input_channels))
        if self.input_channels == 1:
            mono = samples[:, 0]
        else:
            mono = samples.mean(axis=1)
        resampled = self._resample(mono)
        pcm = np.clip(np.round(resampled), -32768, 32767).astype("<i2").tobytes()
        self._output_remainder += pcm

        frames: list[bytes] = []
        while len(self._output_remainder) >= self.frame_bytes:
            frames.append(self._output_remainder[: self.frame_bytes])
            self._output_remainder = self._output_remainder[self.frame_bytes :]
        return frames

    def _resample(self, mono: np.ndarray) -> np.ndarray:
        if self.input_sample_rate == self.output_sample_rate or mono.size == 0:
            return mono
        output_size = max(
            1,
            int(round(mono.size * self.output_sample_rate / self.input_sample_rate)),
        )
        if mono.size == 1:
            return np.full(output_size, mono[0], dtype=np.float32)
        old_positions = np.linspace(0.0, 1.0, num=mono.size, endpoint=False)
        new_positions = np.linspace(0.0, 1.0, num=output_size, endpoint=False)
        return np.interp(new_positions, old_positions, mono).astype(np.float32)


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
        self._thread = threading.Thread(
            target=self._run_capture,
            name=f"pretty-listener-{self.device.source}-{self.device.name}",
            daemon=True,
        )
        self._thread.start()

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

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

    def _run_capture(self) -> None:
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
        try:
            self._process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except Exception as exc:
            self._emit_status(f"Could not start {self.device.name}: {exc}")
            return
        self._read_stream(segmenter)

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

        self._watcher_thread = threading.Thread(
            target=self._watch_devices,
            name="pretty-listener-device-watch",
            daemon=True,
        )
        self._watcher_thread.start()
        self._emit_status("Listening through PulseAudio devices")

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
        self._reconcile_once()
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
            stopped_workers = [
                self._workers.pop(name)
                for name, worker in list(self._workers.items())
                if not worker_is_alive(worker)
            ]
            plan = diff_worker_sets(set(self._workers), set(desired))
            workers_to_stop = [self._workers.pop(name) for name in sorted(plan.stop)]

        for worker in stopped_workers:
            worker.stop()
            self._emit_status(f"Capture stopped: {worker.device.name}")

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
            self._emit_status(f"PulseAudio: {self_count} inputs, {remote_count} outputs")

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


def build_wasapi_capture_devices(
    device_infos: list[dict[str, Any]],
) -> dict[str, CaptureDevice]:
    devices: dict[str, CaptureDevice] = {}
    for info in device_infos:
        try:
            index = int(info["index"])
        except (KeyError, TypeError, ValueError):
            continue
        name = str(info.get("name") or f"Device {index}").strip()
        if not name:
            name = f"Device {index}"
        is_loopback = bool(info.get("isLoopbackDevice"))
        max_input_channels = int(info.get("maxInputChannels") or 0)
        if max_input_channels <= 0:
            continue
        source: Source = "remote" if is_loopback else "self"
        key = f"wasapi:{source}:{index}:{name}"
        try:
            sample_rate = int(float(info.get("defaultSampleRate") or 48_000))
        except (TypeError, ValueError):
            sample_rate = 48_000
        devices[key] = CaptureDevice(
            name=key,
            source=source,
            index=index,
            sample_rate=sample_rate,
            channels=max(1, max_input_channels),
            is_loopback=is_loopback,
            backend="wasapi",
        )
    return devices


class WindowsWasapiCaptureWorker:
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
        self._thread: threading.Thread | None = None
        self._pa: Any | None = None
        self._stream: Any | None = None
        self._stream_sample_rate = sample_rate
        self._stream_channels = channels

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._capture_loop,
            name=f"pretty-listener-wasapi-{self.device.source}-{self.device.index}",
            daemon=True,
        )
        self._thread.start()

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def stop(self) -> None:
        self._stop_event.set()
        stream = self._stream
        if stream is not None:
            try:
                stream.stop_stream()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2)
        pa = self._pa
        if pa is not None:
            try:
                pa.terminate()
            except Exception:
                pass
        self._thread = None
        self._stream = None
        self._pa = None

    def _capture_loop(self) -> None:
        try:
            import pyaudiowpatch as pyaudio
        except ImportError:
            self._emit_status(
                "PyAudioWPatch is not installed. "
                "Install with: python -m pip install -e \".[windows]\""
            )
            return

        try:
            self._pa = pyaudio.PyAudio()
            self._stream_sample_rate = self.sample_rate
            self._stream_channels = self.channels
            try:
                self._stream = self._open_stream(
                    pyaudio=pyaudio,
                    sample_rate=self.sample_rate,
                    channels=self.channels,
                )
            except Exception:
                self._stream_sample_rate = self.device.sample_rate or 48_000
                self._stream_channels = self.device.channels or 1
                self._stream = self._open_stream(
                    pyaudio=pyaudio,
                    sample_rate=self._stream_sample_rate,
                    channels=self._stream_channels,
                )
                self._emit_status(
                    f"{self.device.name}: using native WASAPI format "
                    f"{self._stream_sample_rate} Hz, {self._stream_channels} ch"
                )
        except Exception as exc:
            self._emit_status(f"Could not start {self.device.name}: {exc}")
            self._close_stream_resources()
            return

        segmenter = AudioSegmenter(
            source=self.device.source,
            device_name=self.device.name,
            config=SegmenterConfig(sample_rate=self.sample_rate, frame_ms=self.frame_ms),
        )
        if segmenter.detector_warning:
            self._emit_status(segmenter.detector_warning)

        normalizer = PcmFrameNormalizer(
            input_sample_rate=self._stream_sample_rate,
            input_channels=self._stream_channels,
            output_sample_rate=self.sample_rate,
            frame_ms=self.frame_ms,
            input_format="int16",
        )
        input_frames_per_read = max(
            1,
            int(round(self._stream_sample_rate * self.frame_ms / 1000)),
        )
        frame_started_at = time.time()
        while not self._stop_event.is_set():
            try:
                data = self._stream.read(
                    input_frames_per_read,
                    exception_on_overflow=False,
                )
            except Exception as exc:
                if not self._stop_event.is_set():
                    self._emit_status(f"{self.device.name}: WASAPI read error: {exc}")
                break
            for frame in normalizer.feed(data):
                try:
                    batch = segmenter.process_frame(frame, frame_started_at)
                except Exception as exc:
                    self._emit_status(f"{self.device.name}: capture frame error: {exc}")
                    self._stop_event.set()
                    break
                if segmenter.last_activity is not None and self._on_activity is not None:
                    self._on_activity(segmenter.last_activity)
                if batch is not None:
                    self._on_batch(batch)
                frame_started_at += segmenter.config.frame_seconds

        batch = segmenter.flush()
        if batch is not None:
            self._on_batch(batch)
        self._close_stream_resources()

    def _open_stream(self, pyaudio: Any, sample_rate: int, channels: int) -> Any:
        if self._pa is None or self.device.index is None:
            raise RuntimeError(f"{self.device.name}: invalid WASAPI device")
        return self._pa.open(
            format=pyaudio.paInt16,
            channels=channels,
            rate=sample_rate,
            frames_per_buffer=max(1, int(round(sample_rate * self.frame_ms / 1000))),
            input=True,
            input_device_index=self.device.index,
        )

    def _emit_status(self, message: str) -> None:
        if self._on_status is not None:
            self._on_status(message)

    def _close_stream_resources(self) -> None:
        stream = self._stream
        if stream is not None:
            try:
                stream.stop_stream()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass
        pa = self._pa
        if pa is not None:
            try:
                pa.terminate()
            except Exception:
                pass
        self._stream = None
        self._pa = None


class WindowsWasapiBackend:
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
        self._workers: dict[str, WindowsWasapiCaptureWorker] = {}
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._watcher_thread: threading.Thread | None = None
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
        self._ensure_wasapi_available()
        with self._lock:
            if self._watcher_thread is not None:
                return
            self._on_batch = on_batch
            self._on_status = on_status
            self._on_activity = on_activity
            self._last_worker_summary = None
            self._stop_event.clear()

        self._watcher_thread = threading.Thread(
            target=self._watch_devices,
            name="pretty-listener-wasapi-device-watch",
            daemon=True,
        )
        self._watcher_thread.start()
        self._emit_status("Listening through WASAPI devices")

    def stop(self) -> None:
        self._stop_event.set()
        if self._watcher_thread is not None:
            self._watcher_thread.join(timeout=2)
        with self._lock:
            workers = list(self._workers.values())
            self._workers.clear()
            self._watcher_thread = None
        for worker in workers:
            worker.stop()
        self._emit_status("Stopped")

    def _watch_devices(self) -> None:
        self._reconcile_once()
        while not self._stop_event.wait(self.reconcile_seconds):
            self._reconcile_once()

    def _reconcile_once(self) -> None:
        try:
            desired = self._desired_devices()
        except Exception as exc:
            self._emit_status(f"Could not list WASAPI devices: {exc}")
            return

        with self._lock:
            stopped_workers = [
                self._workers.pop(name)
                for name, worker in list(self._workers.items())
                if not worker_is_alive(worker)
            ]
            plan = diff_worker_sets(set(self._workers), set(desired))
            workers_to_stop = [self._workers.pop(name) for name in sorted(plan.stop)]

        for worker in stopped_workers:
            worker.stop()
            self._emit_status(f"Capture stopped: {worker.device.name}")

        for worker in workers_to_stop:
            worker.stop()
            self._emit_status(f"Stopped capture: {worker.device.name}")

        for name in sorted(plan.start):
            self._start_worker(desired[name])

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
            self._emit_status(f"WASAPI: {self_count} inputs, {remote_count} outputs")

    def _ensure_wasapi_available(self) -> None:
        try:
            import pyaudiowpatch as pyaudio
        except ImportError as exc:
            raise RuntimeError(
                "PyAudioWPatch is not installed. "
                "Install with: python -m pip install -e \".[windows]\""
            ) from exc

        pa = pyaudio.PyAudio()
        try:
            pa.get_host_api_info_by_type(pyaudio.paWASAPI)
        finally:
            pa.terminate()

    def _start_worker(self, device: CaptureDevice) -> None:
        if self._on_batch is None:
            return
        worker = WindowsWasapiCaptureWorker(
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
        try:
            import pyaudiowpatch as pyaudio
        except ImportError as exc:
            raise RuntimeError(
                "PyAudioWPatch is not installed. "
                "Install with: python -m pip install -e \".[windows]\""
            ) from exc

        pa = pyaudio.PyAudio()
        try:
            pa.get_host_api_info_by_type(pyaudio.paWASAPI)
            infos = list(pa.get_device_info_generator_by_host_api(pyaudio.paWASAPI))
        finally:
            pa.terminate()
        return build_wasapi_capture_devices(infos)

    def _emit_status(self, message: str) -> None:
        if self._on_status is not None:
            self._on_status(message)
