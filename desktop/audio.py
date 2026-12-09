from __future__ import annotations

import select
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Protocol

import numpy as np

from .config import CHANNELS, DEVICE_RECONCILE_SECONDS, FRAME_MS, SAMPLE_RATE
from .models import ActivityUpdate, AudioBatch, Source
from .segmentation import AudioSegmenter, SegmenterConfig

BatchCallback = Callable[[AudioBatch], None]
ActivityCallback = Callable[[ActivityUpdate], None]
StatusCallback = Callable[[str], None]
EVENT_RECONCILE_DELAY_SECONDS = 0.25
AUDIO_DEVICE_AUTO = "__auto__"
AUDIO_DEVICE_DISABLED = "__disabled__"


class AudioBackend(Protocol):
    def list_devices(self) -> list[str]:
        ...

    def list_capture_devices(self) -> list[CaptureDevice]:
        ...

    def start(
        self,
        on_batch: BatchCallback,
        on_status: StatusCallback | None = None,
        on_activity: ActivityCallback | None = None,
        device_selection: CaptureDeviceSelection | None = None,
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
    is_default: bool = False


@dataclass(frozen=True)
class CaptureDeviceSelection:
    """At most one microphone and one system-output capture device.

    A ``None`` or ``AUDIO_DEVICE_DISABLED`` choice disables that source.
    ``AUDIO_DEVICE_AUTO`` selects the OS default when marked, otherwise the
    lexicographically first device. Any other value is an exact device name.
    """

    self_device_name: str | None = AUDIO_DEVICE_AUTO
    remote_device_name: str | None = AUDIO_DEVICE_AUTO

    def choice_for(self, source: Source) -> str | None:
        return (
            self.self_device_name
            if source == "self"
            else self.remote_device_name
        )


class AudioDeviceSelectionError(RuntimeError):
    pass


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


def build_capture_devices(
    sources: list[PulseAudioSource],
    *,
    default_source_name: str | None = None,
    default_sink_name: str | None = None,
) -> dict[str, CaptureDevice]:
    devices: dict[str, CaptureDevice] = {}
    default_monitor_name = (
        f"{default_sink_name}.monitor" if default_sink_name else None
    )
    for pulse_source in sources:
        source: Source = "remote" if pulse_source.name.endswith(".monitor") else "self"
        devices[pulse_source.name] = CaptureDevice(
            name=pulse_source.name,
            source=source,
            is_default=(
                pulse_source.name == default_source_name
                if source == "self"
                else pulse_source.name == default_monitor_name
            ),
        )
    return devices


def select_capture_devices(
    devices: Mapping[str, CaptureDevice] | list[CaptureDevice],
    selection: CaptureDeviceSelection,
) -> dict[str, CaptureDevice]:
    """Resolve exactly zero or one device per source without source fallback."""

    values = list(devices.values()) if isinstance(devices, Mapping) else list(devices)
    selected: dict[str, CaptureDevice] = {}
    for source in ("self", "remote"):
        choice = selection.choice_for(source)
        if choice is None or choice == AUDIO_DEVICE_DISABLED:
            continue
        candidates = sorted(
            (device for device in values if device.source == source),
            key=lambda device: (
                not device.is_default,
                device.name.casefold(),
                device.name,
            ),
        )
        if choice == AUDIO_DEVICE_AUTO:
            if candidates:
                selected[candidates[0].name] = candidates[0]
            continue
        exact = next((device for device in candidates if device.name == choice), None)
        if exact is None:
            raise AudioDeviceSelectionError(
                f"Selected {source} audio device is unavailable: {choice}"
            )
        selected[exact.name] = exact
    return selected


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

    def list_capture_devices(self) -> list[CaptureDevice]:
        return []

    def start(
        self,
        on_batch: BatchCallback,
        on_status: StatusCallback | None = None,
        on_activity: ActivityCallback | None = None,
        device_selection: CaptureDeviceSelection | None = None,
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
        self._resample_buffer = np.empty((0,), dtype=np.float64)
        self._resample_buffer_start = 0
        self._resample_total_input = 0
        self._resample_next_output = 0
        self._resample_radius = 32
        self._finalized = False

    def feed(self, data: bytes) -> list[bytes]:
        if self._finalized:
            raise RuntimeError("Cannot feed a finalized PCM normalizer.")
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
            mono = self._phase_safe_downmix(samples)
        resampled = self._resample(mono)
        self._append_output(resampled)

        return self._take_complete_frames()

    def flush(self, *, pad: bool = False) -> list[bytes]:
        """Finalize resampling and return remaining complete PCM frames.

        Capture workers use ``pad=True`` so a final sub-frame fragment reaches
        the VAD before its own flush.  Zero padding is bounded by one output
        frame and therefore cannot invent speech at the end of a recording.
        Repeated calls are idempotent.
        """

        if self._finalized:
            return []
        self._finalized = True
        self._input_remainder = b""
        if self.input_sample_rate != self.output_sample_rate:
            self._append_output(
                self._resample(np.empty((0,), dtype=np.float32), final=True)
            )

        frames = self._take_complete_frames()
        if pad and self._output_remainder:
            padded = self._output_remainder.ljust(self.frame_bytes, b"\0")
            frames.append(padded)
        self._output_remainder = b""
        return frames

    def _append_output(self, samples: np.ndarray) -> None:
        if samples.size == 0:
            return
        pcm = np.clip(np.round(samples), -32768, 32767).astype("<i2").tobytes()
        self._output_remainder += pcm

    def _take_complete_frames(self) -> list[bytes]:
        frames: list[bytes] = []
        while len(self._output_remainder) >= self.frame_bytes:
            frames.append(self._output_remainder[: self.frame_bytes])
            self._output_remainder = self._output_remainder[self.frame_bytes :]
        return frames

    def _phase_safe_downmix(self, samples: np.ndarray) -> np.ndarray:
        """Downmix multichannel capture without cancelling anti-phase speech.

        Normal stereo remains an arithmetic mean. A single channel is selected
        for the current payload only when the other channels are effectively
        silent or the mean nearly disappears compared with an individual
        channel. Capture layouts can move speech between L/R over time, so a
        decision made from one short payload must not pin a channel forever.
        """

        channel_rms = np.sqrt(np.mean(np.square(samples), axis=0))
        strongest = int(np.argmax(channel_rms))
        strongest_rms = float(channel_rms[strongest])
        if strongest_rms <= 1.0:
            return samples.mean(axis=1)
        other_rms = np.delete(channel_rms, strongest)
        if other_rms.size and float(np.max(other_rms)) <= strongest_rms * 0.1:
            return samples[:, strongest]
        downmix = samples.mean(axis=1)
        downmix_rms = float(np.sqrt(np.mean(np.square(downmix))))
        if downmix_rms <= strongest_rms * 0.2:
            return samples[:, strongest]
        return downmix

    def _resample(self, mono: np.ndarray, *, final: bool = False) -> np.ndarray:
        """Stateful band-limited resampling with a rational output clock.

        Output positions are derived from integer sample counters, rather than
        rounding every callback independently.  A causal windowed-sinc low-pass
        filter prevents frequencies above the output Nyquist limit from aliasing
        into the speech band.  Its bounded delay keeps ``feed`` frame-compatible
        while persistent history makes output independent of callback boundaries.
        """

        if self.input_sample_rate == self.output_sample_rate:
            return mono
        if mono.size:
            values = mono.astype(np.float64, copy=False)
            if self._resample_buffer.size:
                self._resample_buffer = np.concatenate(
                    (self._resample_buffer, values)
                )
            else:
                self._resample_buffer = values.copy()
            self._resample_total_input += int(values.size)

        if self._resample_total_input <= 0:
            return np.empty((0,), dtype=np.float32)

        if final:
            target_count = max(
                0,
                int(
                    round(
                        self._resample_total_input
                        * self.output_sample_rate
                        / self.input_sample_rate
                    )
                ),
            )
        else:
            target_count = int(
                np.floor(
                    self._resample_total_input
                    * self.output_sample_rate
                    / self.input_sample_rate
                )
            )

        produced: list[np.ndarray] = []
        while self._resample_next_output < target_count:
            output_indexes = np.arange(
                self._resample_next_output,
                min(target_count, self._resample_next_output + 4096),
                dtype=np.int64,
            )
            positions = (
                output_indexes.astype(np.float64)
                * self.input_sample_rate
                / self.output_sample_rate
            )
            # Center the symmetric FIR in the past.  This introduces only
            # radius/input_rate seconds of deterministic delay and never needs
            # samples from a future callback.
            filter_positions = positions - self._resample_radius
            centers = np.floor(filter_positions).astype(np.int64)

            offsets = np.arange(
                -self._resample_radius + 1,
                self._resample_radius + 1,
                dtype=np.int64,
            )
            source_indexes = centers[:, None] + offsets[None, :]
            distances = filter_positions[:, None] - source_indexes
            cutoff = min(
                1.0,
                self.output_sample_rate / self.input_sample_rate,
            ) * 0.94
            window = 0.5 + 0.5 * np.cos(
                np.pi * distances / self._resample_radius
            )
            window[np.abs(distances) > self._resample_radius] = 0.0
            weights = cutoff * np.sinc(cutoff * distances) * window

            local_indexes = source_indexes - self._resample_buffer_start
            valid = (
                (source_indexes >= 0)
                & (source_indexes < self._resample_total_input)
                & (local_indexes >= 0)
                & (local_indexes < self._resample_buffer.size)
            )
            safe_indexes = np.clip(
                local_indexes,
                0,
                max(0, self._resample_buffer.size - 1),
            )
            source_values = self._resample_buffer[safe_indexes]
            weights = np.where(valid, weights, 0.0)
            weight_sums = np.sum(weights, axis=1)
            nonzero = np.abs(weight_sums) > 1e-12
            normalized = np.zeros_like(weights)
            normalized[nonzero] = (
                weights[nonzero] / weight_sums[nonzero, None]
            )
            produced.append(np.sum(source_values * normalized, axis=1))
            self._resample_next_output += int(output_indexes.size)

            if output_indexes.size == 0:
                break

        if final:
            self._resample_buffer = np.empty((0,), dtype=np.float64)
            self._resample_buffer_start = self._resample_total_input
        else:
            next_position = (
                self._resample_next_output
                * self.input_sample_rate
                / self.output_sample_rate
            )
            keep_from = max(
                0,
                int(np.floor(next_position)) - (self._resample_radius * 2) - 1,
            )
            drop_count = min(
                self._resample_buffer.size,
                max(0, keep_from - self._resample_buffer_start),
            )
            if drop_count:
                self._resample_buffer = self._resample_buffer[drop_count:].copy()
                self._resample_buffer_start += int(drop_count)

        if not produced:
            return np.empty((0,), dtype=np.float32)
        return np.concatenate(produced).astype(np.float32, copy=False)


class _BatchCallbackGate:
    """Prevent a capture worker from invoking its batch callback after stop.

    ``close`` waits for an already-running callback and rejects every later
    attempt. Workers close the gate only after their normal/forced join path,
    allowing ``AudioSegmenter.flush()`` to publish the tail whenever the
    capture thread can terminate normally.
    """

    def __init__(self, callback: BatchCallback) -> None:
        self._callback = callback
        self._condition = threading.Condition()
        self._closed = False
        self._inflight = 0

    def emit(self, batch: AudioBatch) -> bool:
        with self._condition:
            if self._closed:
                return False
            self._inflight += 1
        try:
            self._callback(batch)
        finally:
            with self._condition:
                self._inflight -= 1
                if self._inflight == 0:
                    self._condition.notify_all()
        return True

    def close(self) -> None:
        with self._condition:
            self._closed = True
            while self._inflight:
                self._condition.wait()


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
        self._batch_callback = _BatchCallbackGate(on_batch)
        self._on_activity = on_activity
        self._on_status = on_status
        self._stop_event = threading.Event()
        self._process: subprocess.Popen[bytes] | None = None
        self._thread: threading.Thread | None = None
        self._resource_lock = threading.RLock()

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

    def request_stop(self) -> None:
        self._stop_event.set()
        with self._resource_lock:
            process = self._process
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass

    def stop(self) -> None:
        self.request_stop()
        with self._resource_lock:
            process = self._process
        thread = self._thread
        if thread is not None:
            thread.join(timeout=2)
        # The capture thread may have completed Popen just after request_stop().
        # Re-read the shared process before the forced-unblock phase.
        with self._resource_lock:
            process = self._process or process
        if process is not None and process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass
        if thread is not None and thread.is_alive():
            # ``kill`` unblocks a pending stdout read. Wait once more so the
            # capture thread can publish AudioSegmenter.flush() before return.
            thread.join(timeout=2)
        # If a platform read remains stuck even after kill, fail closed: no
        # callback from that orphan thread can enter a finished/new session.
        self._batch_callback.close()
        if thread is not None and thread.is_alive():
            self._emit_status(
                f"{self.device.name}: capture thread did not stop; "
                "late audio callbacks were disabled"
            )
        self._thread = None
        with self._resource_lock:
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
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except Exception as exc:
            self._emit_status(f"Could not start {self.device.name}: {exc}")
            return
        with self._resource_lock:
            self._process = process
            stop_was_requested = self._stop_event.is_set()
        if stop_was_requested and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass
        try:
            self._read_stream(segmenter, process)
        finally:
            with self._resource_lock:
                if self._process is process:
                    self._process = None
            # Once the reader exits there must not be an unobserved ``parec``
            # child left writing into a pipe.  This also closes the narrow race
            # where Stop happened immediately before Popen completed.
            if process.poll() is None:
                try:
                    process.terminate()
                except OSError:
                    pass
            try:
                process.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                except OSError:
                    pass
                try:
                    process.wait(timeout=0.2)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            except OSError:
                pass

    def _read_stream(
        self,
        segmenter: AudioSegmenter,
        process: subprocess.Popen[bytes],
    ) -> None:
        stdout = process.stdout
        if stdout is None:
            return

        normalizer = PcmFrameNormalizer(
            input_sample_rate=self.sample_rate,
            input_channels=self.channels,
            output_sample_rate=self.sample_rate,
            frame_ms=self.frame_ms,
        )
        read_size = segmenter.frame_bytes * self.channels

        def read_frames() -> Iterator[bytes]:
            while not self._stop_event.is_set():
                data = stdout.read(read_size)
                if not data:
                    break
                yield from normalizer.feed(data)
            yield from normalizer.flush(pad=True)

        frame_started_at = time.time()
        for frame in read_frames():
            try:
                batch = segmenter.process_frame(frame, frame_started_at)
            except Exception as exc:
                self._emit_status(f"{self.device.name}: capture frame error: {exc}")
                break

            if segmenter.last_activity is not None and self._on_activity is not None:
                self._on_activity(segmenter.last_activity)
            if batch is not None:
                self._emit_batch(batch)
            frame_started_at += segmenter.config.frame_seconds

        batch = segmenter.flush()
        if batch is not None:
            self._emit_batch(batch)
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

    def _emit_batch(self, batch: AudioBatch) -> bool:
        return self._batch_callback.emit(batch)


class LinuxPulseAudioBackend:
    def __init__(
        self,
        sample_rate: int = SAMPLE_RATE,
        channels: int = CHANNELS,
        frame_ms: int = FRAME_MS,
        reconcile_seconds: float = DEVICE_RECONCILE_SECONDS,
        device_selection: CaptureDeviceSelection | None = None,
    ) -> None:
        self.sample_rate = sample_rate
        self.channels = channels
        self.frame_ms = frame_ms
        self.reconcile_seconds = reconcile_seconds
        self._device_selection = device_selection
        self._workers: dict[str, CaptureWorker] = {}
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._watcher_thread: threading.Thread | None = None
        self._subscribe_process: subprocess.Popen[str] | None = None
        self._on_batch: BatchCallback | None = None
        self._batch_callback_gate: _BatchCallbackGate | None = None
        self._on_activity: ActivityCallback | None = None
        self._on_status: StatusCallback | None = None
        self._last_worker_summary: tuple[int, int] | None = None

    def list_devices(self) -> list[str]:
        return sorted(self._available_devices().keys())

    def list_capture_devices(self) -> list[CaptureDevice]:
        return sorted(self._available_devices().values(), key=lambda item: item.name)

    def start(
        self,
        on_batch: BatchCallback,
        on_status: StatusCallback | None = None,
        on_activity: ActivityCallback | None = None,
        device_selection: CaptureDeviceSelection | None = None,
    ) -> None:
        with self._lock:
            if self._watcher_thread is not None:
                if self._watcher_thread.is_alive():
                    if self._stop_event.is_set():
                        raise RuntimeError(
                            "Previous PulseAudio capture watcher is still stopping."
                        )
                    return
                self._watcher_thread = None
            if device_selection is not None:
                self._device_selection = device_selection
            gate = _BatchCallbackGate(on_batch)
            self._batch_callback_gate = gate
            self._on_batch = lambda batch: gate.emit(batch)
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
        with self._lock:
            early_workers = list(self._workers.values())
        for worker in early_workers:
            try:
                worker.request_stop()
            except Exception as exc:
                self._emit_status(
                    f"Could not request stop for {worker.device.name}: {exc}"
                )
        watcher = self._watcher_thread
        if self._subscribe_process is not None and self._subscribe_process.poll() is None:
            try:
                self._subscribe_process.terminate()
            except OSError:
                pass
        if watcher is not None:
            watcher.join(timeout=2)
        if self._subscribe_process is not None and self._subscribe_process.poll() is None:
            try:
                self._subscribe_process.kill()
            except OSError:
                pass
        if watcher is not None and watcher.is_alive():
            watcher.join(timeout=2)

        with self._lock:
            workers = list(self._workers.values())
            self._workers.clear()
            self._watcher_thread = (
                watcher if watcher is not None and watcher.is_alive() else None
            )
            self._subscribe_process = None
            gate = self._batch_callback_gate

        # Stop capture on every route before waiting for any one route.  This
        # prevents a slow loopback shutdown from recording extra microphone
        # audio (or vice versa) after the user pressed Stop.
        for worker in workers:
            if worker in early_workers:
                continue
            try:
                worker.request_stop()
            except Exception as exc:
                self._emit_status(
                    f"Could not request stop for {worker.device.name}: {exc}"
                )
        for worker in workers:
            try:
                worker.stop()
            except Exception as exc:
                self._emit_status(f"Could not fully stop {worker.device.name}: {exc}")
        if gate is not None:
            gate.close()
        with self._lock:
            if self._batch_callback_gate is gate:
                self._batch_callback_gate = None
                self._on_batch = None
        self._emit_status("Stopped")

    def _watch_devices(self) -> None:
        self._reconcile_once()
        if self._stop_event.is_set():
            return
        stdout = None
        subscribe_process: subprocess.Popen[str] | None = None
        try:
            subscribe_process = subprocess.Popen(
                ["pactl", "subscribe"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            with self._lock:
                if not self._stop_event.is_set():
                    self._subscribe_process = subscribe_process
                    stdout = subscribe_process.stdout
            if stdout is None:
                try:
                    subscribe_process.terminate()
                    subscribe_process.wait(timeout=0.2)
                except (OSError, subprocess.TimeoutExpired):
                    try:
                        subscribe_process.kill()
                    except OSError:
                        pass
                    try:
                        subscribe_process.wait(timeout=0.2)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                return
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

        if subscribe_process is not None:
            if subscribe_process.poll() is None:
                try:
                    subscribe_process.terminate()
                except OSError:
                    pass
            try:
                subscribe_process.wait(timeout=0.2)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    subscribe_process.kill()
                except OSError:
                    pass
                try:
                    subscribe_process.wait(timeout=0.2)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            with self._lock:
                if self._subscribe_process is subscribe_process:
                    self._subscribe_process = None

    def _reconcile_once(self) -> None:
        try:
            desired = self._desired_devices()
        except AudioDeviceSelectionError as exc:
            self._emit_status(str(exc))
            desired = {}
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

        workers_being_stopped = stopped_workers + workers_to_stop
        # Reconciliation can overlap backend.stop() after these workers have
        # been removed from _workers. Preserve the same two-phase contract for
        # this local group: interrupt every route before joining any route.
        for worker in workers_being_stopped:
            try:
                worker.request_stop()
            except Exception as exc:
                self._emit_status(
                    f"Could not request stop for {worker.device.name}: {exc}"
                )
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
        with self._lock:
            on_batch = self._on_batch
            if on_batch is None or self._stop_event.is_set():
                return
        worker = CaptureWorker(
            device=device,
            sample_rate=self.sample_rate,
            channels=self.channels,
            frame_ms=self.frame_ms,
            on_batch=on_batch,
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
            keep = not self._stop_event.is_set() and self._on_batch is on_batch
            if keep:
                self._workers[device.name] = worker
        if not keep:
            worker.stop()
            return
        self._emit_status(f"Started capture: {device.name}")

    def _desired_devices(self) -> dict[str, CaptureDevice]:
        available = self._available_devices()
        if self._device_selection is None:
            return available
        return select_capture_devices(available, self._device_selection)

    def _available_devices(self) -> dict[str, CaptureDevice]:
        output = self._run_text(["pactl", "list", "short", "sources"])
        default_source = self._run_optional_text(
            ["pactl", "get-default-source"]
        )
        default_sink = self._run_optional_text(["pactl", "get-default-sink"])
        return build_capture_devices(
            parse_pulseaudio_sources(output),
            default_source_name=default_source,
            default_sink_name=default_sink,
        )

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

    def _run_optional_text(self, command: list[str]) -> str | None:
        try:
            value = self._run_text(command).strip()
        except Exception:
            return None
        return value or None


def build_wasapi_capture_devices(
    device_infos: list[dict[str, Any]],
    *,
    default_self_index: int | None = None,
    default_remote_index: int | None = None,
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
            is_default=(
                bool(
                    info.get("isDefaultDevice")
                    or info.get("isDefault")
                    or info.get("isDefaultInputDevice")
                )
                or (
                    index == default_remote_index
                    if source == "remote"
                    else index == default_self_index
                )
            ),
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
        self._batch_callback = _BatchCallbackGate(on_batch)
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

    def request_stop(self) -> None:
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

    def stop(self) -> None:
        self.request_stop()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=2)
        pa = self._pa
        if pa is not None:
            try:
                pa.terminate()
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            # PortAudio termination is the forced unblock path for a read
            # which did not respond to stream.close().
            thread.join(timeout=2)
        self._batch_callback.close()
        if thread is not None and thread.is_alive():
            self._emit_status(
                f"{self.device.name}: WASAPI capture thread did not stop; "
                "late audio callbacks were disabled"
            )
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
                    self._emit_batch(batch)
                frame_started_at += segmenter.config.frame_seconds

        for frame in normalizer.flush(pad=True):
            try:
                batch = segmenter.process_frame(frame, frame_started_at)
            except Exception as exc:
                self._emit_status(f"{self.device.name}: capture tail error: {exc}")
                break
            if segmenter.last_activity is not None and self._on_activity is not None:
                self._on_activity(segmenter.last_activity)
            if batch is not None:
                self._emit_batch(batch)
            frame_started_at += segmenter.config.frame_seconds

        batch = segmenter.flush()
        if batch is not None:
            self._emit_batch(batch)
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

    def _emit_batch(self, batch: AudioBatch) -> bool:
        return self._batch_callback.emit(batch)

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
        device_selection: CaptureDeviceSelection | None = None,
    ) -> None:
        self.sample_rate = sample_rate
        self.channels = channels
        self.frame_ms = frame_ms
        self.reconcile_seconds = reconcile_seconds
        self._device_selection = device_selection
        self._workers: dict[str, WindowsWasapiCaptureWorker] = {}
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._watcher_thread: threading.Thread | None = None
        self._on_batch: BatchCallback | None = None
        self._batch_callback_gate: _BatchCallbackGate | None = None
        self._on_activity: ActivityCallback | None = None
        self._on_status: StatusCallback | None = None
        self._last_worker_summary: tuple[int, int] | None = None

    def list_devices(self) -> list[str]:
        return sorted(self._available_devices().keys())

    def list_capture_devices(self) -> list[CaptureDevice]:
        return sorted(self._available_devices().values(), key=lambda item: item.name)

    def start(
        self,
        on_batch: BatchCallback,
        on_status: StatusCallback | None = None,
        on_activity: ActivityCallback | None = None,
        device_selection: CaptureDeviceSelection | None = None,
    ) -> None:
        self._ensure_wasapi_available()
        with self._lock:
            if self._watcher_thread is not None:
                if self._watcher_thread.is_alive():
                    if self._stop_event.is_set():
                        raise RuntimeError(
                            "Previous WASAPI capture watcher is still stopping."
                        )
                    return
                self._watcher_thread = None
            if device_selection is not None:
                self._device_selection = device_selection
            gate = _BatchCallbackGate(on_batch)
            self._batch_callback_gate = gate
            self._on_batch = lambda batch: gate.emit(batch)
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
        with self._lock:
            early_workers = list(self._workers.values())
        for worker in early_workers:
            try:
                worker.request_stop()
            except Exception as exc:
                self._emit_status(
                    f"Could not request stop for {worker.device.name}: {exc}"
                )
        watcher = self._watcher_thread
        if watcher is not None:
            watcher.join(timeout=2)
        if watcher is not None and watcher.is_alive():
            watcher.join(timeout=2)
        with self._lock:
            workers = list(self._workers.values())
            self._workers.clear()
            self._watcher_thread = (
                watcher if watcher is not None and watcher.is_alive() else None
            )
            gate = self._batch_callback_gate
        for worker in workers:
            if worker in early_workers:
                continue
            try:
                worker.request_stop()
            except Exception as exc:
                self._emit_status(
                    f"Could not request stop for {worker.device.name}: {exc}"
                )
        for worker in workers:
            try:
                worker.stop()
            except Exception as exc:
                self._emit_status(f"Could not fully stop {worker.device.name}: {exc}")
        if gate is not None:
            gate.close()
        with self._lock:
            if self._batch_callback_gate is gate:
                self._batch_callback_gate = None
                self._on_batch = None
        self._emit_status("Stopped")

    def _watch_devices(self) -> None:
        self._reconcile_once()
        while not self._stop_event.wait(self.reconcile_seconds):
            self._reconcile_once()

    def _reconcile_once(self) -> None:
        try:
            desired = self._desired_devices()
        except AudioDeviceSelectionError as exc:
            self._emit_status(str(exc))
            desired = {}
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

        workers_being_stopped = stopped_workers + workers_to_stop
        for worker in workers_being_stopped:
            try:
                worker.request_stop()
            except Exception as exc:
                self._emit_status(
                    f"Could not request stop for {worker.device.name}: {exc}"
                )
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
        with self._lock:
            on_batch = self._on_batch
            if on_batch is None or self._stop_event.is_set():
                return
        worker = WindowsWasapiCaptureWorker(
            device=device,
            sample_rate=self.sample_rate,
            channels=self.channels,
            frame_ms=self.frame_ms,
            on_batch=on_batch,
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
            keep = not self._stop_event.is_set() and self._on_batch is on_batch
            if keep:
                self._workers[device.name] = worker
        if not keep:
            worker.stop()
            return
        self._emit_status(f"Started capture: {device.name}")

    def _desired_devices(self) -> dict[str, CaptureDevice]:
        available = self._available_devices()
        if self._device_selection is None:
            return available
        return select_capture_devices(available, self._device_selection)

    def _available_devices(self) -> dict[str, CaptureDevice]:
        try:
            import pyaudiowpatch as pyaudio
        except ImportError as exc:
            raise RuntimeError(
                "PyAudioWPatch is not installed. "
                "Install with: python -m pip install -e \".[windows]\""
            ) from exc

        pa = pyaudio.PyAudio()
        try:
            wasapi_info = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
            infos = list(pa.get_device_info_generator_by_host_api(pyaudio.paWASAPI))
            default_self_index = _wasapi_default_input_index(
                wasapi_info,
                _call_optional_device_info(pa, "get_default_input_device_info"),
            )
            default_remote_index = _optional_device_index(
                _call_optional_device_info(pa, "get_default_wasapi_loopback")
            )
        finally:
            pa.terminate()
        return build_wasapi_capture_devices(
            infos,
            default_self_index=default_self_index,
            default_remote_index=default_remote_index,
        )

    def _emit_status(self, message: str) -> None:
        if self._on_status is not None:
            self._on_status(message)


def _call_optional_device_info(pa: Any, method_name: str) -> object | None:
    method = getattr(pa, method_name, None)
    if not callable(method):
        return None
    try:
        return method()
    except Exception:
        return None


def _optional_device_index(value: object) -> int | None:
    if not isinstance(value, Mapping):
        return None
    try:
        return int(value.get("index"))
    except (TypeError, ValueError):
        return None


def _wasapi_default_input_index(
    host_api_info: object,
    generic_default_info: object,
) -> int | None:
    """Resolve the default microphone without crossing PortAudio host APIs."""

    if isinstance(host_api_info, Mapping):
        try:
            value = int(host_api_info.get("defaultInputDevice"))
        except (TypeError, ValueError):
            value = -1
        if value >= 0:
            return value

    if not isinstance(host_api_info, Mapping) or not isinstance(
        generic_default_info,
        Mapping,
    ):
        return None
    try:
        host_index = int(host_api_info.get("index"))
        generic_host_index = int(generic_default_info.get("hostApi"))
        generic_device_index = int(generic_default_info.get("index"))
    except (TypeError, ValueError):
        return None
    if host_index != generic_host_index or generic_device_index < 0:
        return None
    return generic_device_index
