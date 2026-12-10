from __future__ import annotations

import queue
import threading
import time
from typing import Any, Callable, Protocol

import numpy as np

from .audio import (
    ActivityCallback,
    AudioDeviceSelectionError,
    BatchCallback,
    CaptureDevice,
    CaptureDeviceSelection,
    PcmFrameNormalizer,
    StatusCallback,
    _BatchCallbackGate,
    diff_worker_sets,
    select_capture_devices,
    worker_is_alive,
)
from .config import CHANNELS, DEVICE_RECONCILE_SECONDS, FRAME_MS, SAMPLE_RATE
from .models import AudioBatch
from .segmentation import AudioSegmenter, SegmenterConfig

MAC_SYSTEM_AUDIO_KEY = "macos:remote:system"
MAC_NATIVE_SAMPLE_RATE = 48_000
MAC_NATIVE_CHANNELS = 2
_SCREEN_CAPTURE_OUTPUT_CLASS: Any | None = None


class MacMicrophoneProvider(Protocol):
    def list_microphones(self) -> list[dict[str, object]]:
        ...

    def open_recorder(
        self,
        device_id: str,
        sample_rate: int,
        channels: int,
        block_size: int,
    ) -> Any:
        ...


class SoundCardMicrophoneProvider:
    def list_microphones(self) -> list[dict[str, object]]:
        try:
            import soundcard as soundcard
        except ImportError as exc:
            raise RuntimeError(
                "SoundCard is not installed. Install the macOS dependencies."
            ) from exc
        microphones: list[dict[str, object]] = []
        for index, microphone in enumerate(
            soundcard.all_microphones(include_loopback=False)
        ):
            identifier = str(getattr(microphone, "id", "") or index)
            name = str(getattr(microphone, "name", "") or f"Microphone {index}")
            microphones.append({"id": identifier, "name": name})
        return microphones

    def open_recorder(
        self,
        device_id: str,
        sample_rate: int,
        channels: int,
        block_size: int,
    ) -> Any:
        import soundcard as soundcard

        microphone = soundcard.get_microphone(device_id, include_loopback=False)
        return microphone.recorder(
            samplerate=sample_rate,
            channels=channels,
            blocksize=block_size,
        )

    def default_microphone_id(self) -> str | None:
        try:
            import soundcard as soundcard

            microphone = soundcard.default_microphone()
        except Exception:
            return None
        identifier = getattr(microphone, "id", None)
        return str(identifier) if identifier is not None else None


def build_macos_capture_devices(
    microphone_infos: list[dict[str, object]],
    *,
    include_system_audio: bool = True,
    default_microphone_id: str | None = None,
) -> dict[str, CaptureDevice]:
    devices: dict[str, CaptureDevice] = {}
    for index, info in enumerate(microphone_infos):
        identifier = str(info.get("id") or index)
        label = str(info.get("name") or f"Microphone {index}").strip()
        key = f"macos:self:{identifier}:{label}"
        devices[key] = CaptureDevice(
            name=key,
            source="self",
            index=index,
            backend_id=identifier,
            sample_rate=MAC_NATIVE_SAMPLE_RATE,
            channels=1,
            backend="coreaudio",
            is_default=identifier == default_microphone_id,
        )
    if include_system_audio:
        devices[MAC_SYSTEM_AUDIO_KEY] = CaptureDevice(
            name=MAC_SYSTEM_AUDIO_KEY,
            source="remote",
            backend_id="system",
            sample_rate=MAC_NATIVE_SAMPLE_RATE,
            channels=MAC_NATIVE_CHANNELS,
            is_loopback=True,
            backend="screencapturekit",
            is_default=True,
        )
    return devices


class MacMicrophoneCaptureWorker:
    def __init__(
        self,
        device: CaptureDevice,
        provider: MacMicrophoneProvider,
        on_batch: BatchCallback,
        on_activity: ActivityCallback | None,
        on_status: StatusCallback | None,
    ) -> None:
        self.device = device
        self.provider = provider
        self._batch_callback = _BatchCallbackGate(on_batch)
        self._on_activity = on_activity
        self._on_status = on_status
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._recorder: Any | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._capture_loop,
            name=f"pretty-listener-coreaudio-{self.device.index}",
            daemon=True,
        )
        self._thread.start()

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def request_stop(self) -> None:
        self._stop_event.set()
        recorder = self._recorder
        if recorder is not None:
            close = getattr(recorder, "__exit__", None)
            if callable(close):
                try:
                    close(None, None, None)
                except Exception:
                    pass

    def stop(self) -> None:
        self.request_stop()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=2)
        if thread is not None and thread.is_alive():
            # Some CoreAudio recorders only unblock after their context exit
            # has propagated through the native callback queue.
            thread.join(timeout=2)
        self._batch_callback.close()
        if thread is not None and thread.is_alive():
            self._emit_status(
                f"{self.device.name}: CoreAudio capture thread did not stop; "
                "late audio callbacks were disabled"
            )
        self._thread = None
        self._recorder = None

    def _capture_loop(self) -> None:
        block_size = int(MAC_NATIVE_SAMPLE_RATE * FRAME_MS / 1000)
        try:
            context = self.provider.open_recorder(
                self.device.backend_id or "",
                MAC_NATIVE_SAMPLE_RATE,
                1,
                block_size,
            )
            recorder = context.__enter__()
            self._recorder = context
        except Exception as exc:
            self._emit_status(
                f"{self.device.name}: microphone access failed: {exc}. "
                "Check Privacy & Security > Microphone."
            )
            return

        segmenter = AudioSegmenter(
            source="self",
            device_name=self.device.name,
            config=SegmenterConfig(sample_rate=SAMPLE_RATE, frame_ms=FRAME_MS),
        )
        normalizer = PcmFrameNormalizer(
            MAC_NATIVE_SAMPLE_RATE,
            1,
            input_format="float32",
        )
        frame_started_at = time.time()
        try:
            while not self._stop_event.is_set():
                samples = recorder.record(numframes=block_size)
                payload = np.asarray(samples, dtype=np.float32).tobytes()
                for frame in normalizer.feed(payload):
                    batch = segmenter.process_frame(frame, frame_started_at)
                    if segmenter.last_activity is not None and self._on_activity:
                        self._on_activity(segmenter.last_activity)
                    if batch is not None:
                        self._emit_batch(batch)
                    frame_started_at += segmenter.config.frame_seconds
        except Exception as exc:
            if not self._stop_event.is_set():
                self._emit_status(f"{self.device.name}: CoreAudio read error: {exc}")
        finally:
            for frame in normalizer.flush(pad=True):
                try:
                    batch = segmenter.process_frame(frame, frame_started_at)
                except Exception as exc:
                    self._emit_status(
                        f"{self.device.name}: microphone tail error: {exc}"
                    )
                    break
                if segmenter.last_activity is not None and self._on_activity:
                    self._on_activity(segmenter.last_activity)
                if batch is not None:
                    self._emit_batch(batch)
                frame_started_at += segmenter.config.frame_seconds
            batch = segmenter.flush()
            if batch is not None:
                self._emit_batch(batch)
            try:
                context.__exit__(None, None, None)
            except Exception:
                pass
            self._recorder = None

    def _emit_status(self, message: str) -> None:
        if self._on_status:
            self._on_status(message)

    def _emit_batch(self, batch: AudioBatch) -> bool:
        return self._batch_callback.emit(batch)


class ScreenCaptureKitBridge:
    """Small lazy PyObjC bridge that exposes system audio as PCM callbacks."""

    def __init__(self) -> None:
        self._stream: Any | None = None
        self._delegate: Any | None = None
        self._stop_event = threading.Event()

    def start(
        self,
        callback: Callable[[bytes, int, int, str], None],
        error_callback: Callable[[str], None] | None = None,
    ) -> None:
        if self._stop_event.is_set():
            return
        try:
            import CoreAudio
            import CoreMedia
            from Foundation import NSObject
            import objc
            import ScreenCaptureKit
        except ImportError as exc:
            raise RuntimeError(
                "ScreenCaptureKit PyObjC bindings are not installed."
            ) from exc

        global _SCREEN_CAPTURE_OUTPUT_CLASS
        if _SCREEN_CAPTURE_OUTPUT_CLASS is None:
            class PrettyListenerStreamOutput(NSObject):  # type: ignore[misc, valid-type]
                def initWithOwner_(self, owner: Any) -> Any:
                    self = objc.super(PrettyListenerStreamOutput, self).init()
                    if self is not None:
                        self.owner = owner
                    return self

                def stream_didOutputSampleBuffer_ofType_(
                    self, stream: Any, sample_buffer: Any, output_type: int
                ) -> None:
                    owner = self.owner
                    if (
                        output_type != owner.audio_output_type
                        or owner.bridge._stop_event.is_set()
                    ):
                        return
                    try:
                        payload, sample_rate, channels, sample_format = (
                            owner.bridge._extract_audio_buffer(
                                sample_buffer,
                                CoreAudio=owner.CoreAudio,
                                CoreMedia=owner.CoreMedia,
                            )
                        )
                        if payload:
                            owner.callback(payload, sample_rate, channels, sample_format)
                    except Exception as exc:
                        if not owner.reported_audio_error:
                            owner.reported_audio_error = True
                            if owner.error_callback is not None:
                                owner.error_callback(str(exc))
                        return

                def stream_didStopWithError_(
                    self, stream: Any, error: Any
                ) -> None:
                    self.owner.bridge._stop_event.set()

            _SCREEN_CAPTURE_OUTPUT_CLASS = PrettyListenerStreamOutput

        delegate_owner = type(
            "ScreenCaptureDelegateOwner",
            (),
            {
                "bridge": self,
                "callback": callback,
                "error_callback": error_callback,
                "reported_audio_error": False,
                "CoreAudio": CoreAudio,
                "CoreMedia": CoreMedia,
                "audio_output_type": ScreenCaptureKit.SCStreamOutputTypeAudio,
            },
        )()

        content_event = threading.Event()
        content_result: dict[str, Any] = {}

        def content_ready(content: Any, error: Any) -> None:
            content_result["content"] = content
            content_result["error"] = error
            content_event.set()

        ScreenCaptureKit.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
            True, True, content_ready
        )
        if not self._wait_for_native_completion(content_event, timeout=20):
            if self._stop_event.is_set():
                return
            raise RuntimeError("Timed out while requesting ScreenCaptureKit permission")
        if content_result.get("error") is not None:
            raise RuntimeError(str(content_result["error"]))
        if self._stop_event.is_set():
            return
        content = content_result.get("content")
        displays = list(getattr(content, "displays", lambda: [])())
        if not displays:
            raise RuntimeError("ScreenCaptureKit did not return a display")

        content_filter = ScreenCaptureKit.SCContentFilter.alloc().initWithDisplay_excludingWindows_(
            displays[0], []
        )
        configuration = ScreenCaptureKit.SCStreamConfiguration.alloc().init()
        configuration.setCapturesAudio_(True)
        configuration.setExcludesCurrentProcessAudio_(True)
        configuration.setSampleRate_(MAC_NATIVE_SAMPLE_RATE)
        configuration.setChannelCount_(MAC_NATIVE_CHANNELS)
        configuration.setShowsCursor_(False)
        configuration.setWidth_(2)
        configuration.setHeight_(2)
        configuration.setQueueDepth_(3)

        audio_output_type = ScreenCaptureKit.SCStreamOutputTypeAudio
        self._delegate = _SCREEN_CAPTURE_OUTPUT_CLASS.alloc().initWithOwner_(delegate_owner)
        self._stream = ScreenCaptureKit.SCStream.alloc().initWithFilter_configuration_delegate_(
            content_filter, configuration, self._delegate
        )
        add_result = self._stream.addStreamOutput_type_sampleHandlerQueue_error_(
            self._delegate,
            audio_output_type,
            None,
            None,
        )
        if isinstance(add_result, tuple):
            added, add_error = add_result
        else:
            added, add_error = bool(add_result), None
        if not added:
            raise RuntimeError(str(add_error or "could not add ScreenCaptureKit audio output"))
        if self._stop_event.is_set():
            self._stream = None
            self._delegate = None
            return

        started = threading.Event()
        start_error: list[Any] = []

        def capture_started(error: Any) -> None:
            if error is not None:
                start_error.append(error)
            started.set()

        self._stream.startCaptureWithCompletionHandler_(capture_started)
        if not self._wait_for_native_completion(started, timeout=20):
            if self._stop_event.is_set():
                return
            raise RuntimeError("Timed out while starting ScreenCaptureKit")
        if start_error:
            raise RuntimeError(str(start_error[0]))

    def request_stop(self) -> None:
        # Delegate callbacks consult this event before copying/enqueuing PCM.
        # Native shutdown remains in stop(), allowing the consumer to drain all
        # buffers that were already copied without blocking other workers'
        # request_stop phase.
        self._stop_event.set()

    def stop(self) -> None:
        self.request_stop()
        stream = self._stream
        if stream is not None:
            stopped = threading.Event()
            try:
                stream.stopCaptureWithCompletionHandler_(lambda error: stopped.set())
                stopped.wait(3)
            except Exception:
                pass
        self._stream = None
        self._delegate = None

    def _wait_for_native_completion(
        self,
        event: threading.Event,
        *,
        timeout: float,
    ) -> bool:
        deadline = time.monotonic() + timeout
        while not event.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            if self._stop_event.wait(min(0.05, remaining)):
                return event.is_set()
        return True

    @staticmethod
    def _extract_audio_buffer(
        sample_buffer: Any,
        *,
        CoreAudio: Any,
        CoreMedia: Any,
    ) -> tuple[bytes, int, int, str]:
        format_description = CoreMedia.CMSampleBufferGetFormatDescription(sample_buffer)
        stream_description = CoreMedia.CMAudioFormatDescriptionGetStreamBasicDescription(
            format_description
        )
        if isinstance(stream_description, tuple):
            stream_description = stream_description[-1]
        sample_rate = int(getattr(stream_description, "mSampleRate", MAC_NATIVE_SAMPLE_RATE))
        channels = int(
            getattr(stream_description, "mChannelsPerFrame", MAC_NATIVE_CHANNELS)
        )
        flags = int(getattr(stream_description, "mFormatFlags", 0))
        sample_format = (
            "float32"
            if flags & int(getattr(CoreAudio, "kAudioFormatFlagIsFloat", 1))
            else "int16"
        )
        block = CoreMedia.CMSampleBufferGetDataBuffer(sample_buffer)
        length = int(CoreMedia.CMBlockBufferGetDataLength(block))
        copied = CoreMedia.CMBlockBufferCopyDataBytes(block, 0, length, None)
        if isinstance(copied, tuple):
            status, payload = copied[0], copied[-1]
            if status not in (0, None):
                raise RuntimeError(f"CMBlockBufferCopyDataBytes failed: {status}")
        else:
            payload = copied
        return bytes(payload), sample_rate, max(1, channels), sample_format


class MacSystemAudioCaptureWorker:
    def __init__(
        self,
        device: CaptureDevice,
        on_batch: BatchCallback,
        on_activity: ActivityCallback | None,
        on_status: StatusCallback | None,
        bridge_factory: Callable[[], ScreenCaptureKitBridge] = ScreenCaptureKitBridge,
    ) -> None:
        self.device = device
        self._batch_callback = _BatchCallbackGate(on_batch)
        self._on_activity = on_activity
        self._on_status = on_status
        self._bridge_factory = bridge_factory
        self._queue: queue.Queue[tuple[bytes, int, int, str]] = queue.Queue(maxsize=64)
        self._enqueue_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._bridge: ScreenCaptureKitBridge | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._capture_loop,
            name="pretty-listener-screencapturekit",
            daemon=True,
        )
        self._thread.start()

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def request_stop(self) -> None:
        bridge = self._bridge
        if bridge is not None:
            try:
                request_stop = getattr(bridge, "request_stop", None)
                if callable(request_stop):
                    request_stop()
            except Exception as exc:
                self._emit_status(
                    f"{self.device.name}: could not request system-audio stop: {exc}"
                )
        # Serialize the stop boundary with enqueue's check-and-put.  Anything
        # accepted before this lock is released is already visible to the
        # draining consumer; anything arriving afterwards is rejected.
        with self._enqueue_lock:
            self._stop_event.set()

    def stop(self) -> None:
        self.request_stop()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=3)
        if thread is not None and thread.is_alive():
            # ScreenCaptureKit stop is asynchronous; allow the capture loop's
            # finally block to flush after the native stream has stopped.
            thread.join(timeout=3)
        self._batch_callback.close()
        if thread is not None and thread.is_alive():
            self._emit_status(
                f"{self.device.name}: system-audio capture thread did not stop; "
                "late audio callbacks were disabled"
            )
        self._thread = None
        self._bridge = None

    def _capture_loop(self) -> None:
        self._bridge = self._bridge_factory()
        bridge = self._bridge

        def enqueue(payload: bytes, rate: int, channels: int, fmt: str) -> None:
            with self._enqueue_lock:
                if self._stop_event.is_set():
                    return
                try:
                    self._queue.put_nowait((payload, rate, channels, fmt))
                except queue.Full:
                    try:
                        self._queue.get_nowait()
                        self._queue.put_nowait((payload, rate, channels, fmt))
                    except queue.Empty:
                        pass

        try:
            bridge.start(
                enqueue,
                lambda message: self._emit_status(
                    f"System audio buffer error: {message}"
                ),
            )
        except Exception as exc:
            self._emit_status(
                "System audio capture is unavailable: "
                f"{exc}. Check Privacy & Security > Screen & System Audio Recording."
            )
            try:
                bridge.stop()
            except Exception:
                pass
            return

        segmenter: AudioSegmenter | None = None
        normalizer: PcmFrameNormalizer | None = None
        normalizer_key: tuple[int, int, str] | None = None

        def process_frames(segmenter: AudioSegmenter, frames: list[bytes]) -> None:
            nonlocal frame_started_at
            for frame in frames:
                batch = segmenter.process_frame(frame, frame_started_at)
                if segmenter.last_activity is not None and self._on_activity:
                    self._on_activity(segmenter.last_activity)
                if batch is not None:
                    self._emit_batch(batch)
                frame_started_at += segmenter.config.frame_seconds

        try:
            try:
                segmenter = AudioSegmenter(
                    source="remote",
                    device_name=self.device.name,
                    config=SegmenterConfig(sample_rate=SAMPLE_RATE, frame_ms=FRAME_MS),
                )
            except Exception as exc:
                self._emit_status(
                    f"{self.device.name}: could not initialize speech detection: {exc}"
                )
                return

            frame_started_at = time.time()
            while True:
                try:
                    payload, rate, channels, sample_format = self._queue.get(
                        timeout=0.05 if self._stop_event.is_set() else 0.25
                    )
                except queue.Empty:
                    if self._stop_event.is_set():
                        break
                    continue
                key = (rate, channels, sample_format)
                if normalizer is None or key != normalizer_key:
                    if normalizer is not None:
                        process_frames(segmenter, normalizer.flush(pad=True))
                    normalizer = PcmFrameNormalizer(
                        rate,
                        channels,
                        input_format=sample_format,
                    )
                    normalizer_key = key
                process_frames(segmenter, normalizer.feed(payload))
        finally:
            try:
                bridge.stop()
            except Exception as exc:
                self._emit_status(
                    f"{self.device.name}: could not finalize system-audio stream: {exc}"
                )
            if segmenter is not None:
                if normalizer is not None:
                    try:
                        process_frames(segmenter, normalizer.flush(pad=True))
                    except Exception as exc:
                        self._emit_status(
                            f"{self.device.name}: system-audio tail error: {exc}"
                        )
                batch = segmenter.flush()
                if batch is not None:
                    self._emit_batch(batch)

    def _emit_status(self, message: str) -> None:
        if self._on_status:
            self._on_status(message)

    def _emit_batch(self, batch: AudioBatch) -> bool:
        return self._batch_callback.emit(batch)


class MacOSAudioBackend:
    def __init__(
        self,
        *,
        microphone_provider: MacMicrophoneProvider | None = None,
        reconcile_seconds: float = DEVICE_RECONCILE_SECONDS,
        system_worker_factory: Callable[..., Any] = MacSystemAudioCaptureWorker,
        device_selection: CaptureDeviceSelection | None = None,
    ) -> None:
        self.microphone_provider = microphone_provider or SoundCardMicrophoneProvider()
        self.reconcile_seconds = reconcile_seconds
        self.system_worker_factory = system_worker_factory
        self._device_selection = device_selection
        self._workers: dict[str, Any] = {}
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._watcher_thread: threading.Thread | None = None
        self._on_batch: BatchCallback | None = None
        self._batch_callback_gate: _BatchCallbackGate | None = None
        self._on_activity: ActivityCallback | None = None
        self._on_status: StatusCallback | None = None
        self._last_worker_summary: tuple[int, int] | None = None

    def list_devices(self) -> list[str]:
        return sorted(self._available_devices())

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
                            "Previous macOS capture watcher is still stopping."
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
            self._stop_event.clear()
            self._last_worker_summary = None
            self._watcher_thread = threading.Thread(
                target=self._watch_devices,
                name="pretty-listener-macos-device-watch",
                daemon=True,
            )
            self._watcher_thread.start()
        self._emit_status("Listening through CoreAudio and ScreenCaptureKit")

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            early_workers = list(self._workers.values())
        for worker in early_workers:
            try:
                request_stop = getattr(worker, "request_stop", None)
                if callable(request_stop):
                    request_stop()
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
                request_stop = getattr(worker, "request_stop", None)
                if callable(request_stop):
                    request_stop()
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

    def _desired_devices(self) -> dict[str, CaptureDevice]:
        available = self._available_devices()
        if self._device_selection is None:
            return available
        return select_capture_devices(available, self._device_selection)

    def _available_devices(self) -> dict[str, CaptureDevice]:
        microphones = self.microphone_provider.list_microphones()
        default_microphone = None
        default_getter = getattr(
            self.microphone_provider,
            "default_microphone_id",
            None,
        )
        if callable(default_getter):
            try:
                default_microphone = default_getter()
            except Exception:
                default_microphone = None
        return build_macos_capture_devices(
            microphones,
            default_microphone_id=default_microphone,
        )

    def _reconcile_once(self) -> None:
        try:
            desired = self._desired_devices()
        except AudioDeviceSelectionError as exc:
            self._emit_status(str(exc))
            desired = {}
        except Exception as exc:
            self._emit_status(f"Could not list CoreAudio devices: {exc}")
            desired = (
                build_macos_capture_devices([], include_system_audio=True)
                if self._device_selection is None
                else {}
            )

        with self._lock:
            dead_names = [
                name for name, worker in self._workers.items() if not worker_is_alive(worker)
            ]
            dead_workers = [self._workers.pop(name) for name in dead_names]
            plan = diff_worker_sets(set(self._workers), set(desired))
            removed_workers = [self._workers.pop(name) for name in sorted(plan.stop)]
        workers_being_stopped = dead_workers + removed_workers
        for worker in workers_being_stopped:
            try:
                request_stop = getattr(worker, "request_stop", None)
                if callable(request_stop):
                    request_stop()
            except Exception as exc:
                self._emit_status(
                    f"Could not request stop for {worker.device.name}: {exc}"
                )
        for worker in workers_being_stopped:
            worker.stop()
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
            if summary != self._last_worker_summary:
                self._last_worker_summary = summary
                self._emit_status(
                    f"macOS audio: {self_count} inputs, {remote_count} system outputs"
                )

    def _start_worker(self, device: CaptureDevice) -> None:
        with self._lock:
            on_batch = self._on_batch
            if on_batch is None or self._stop_event.is_set():
                return
        if device.source == "remote":
            worker = self.system_worker_factory(
                device,
                on_batch,
                self._on_activity,
                self._on_status,
            )
        else:
            worker = MacMicrophoneCaptureWorker(
                device,
                self.microphone_provider,
                on_batch,
                self._on_activity,
                self._on_status,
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

    def _emit_status(self, message: str) -> None:
        if self._on_status:
            self._on_status(message)
