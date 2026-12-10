from __future__ import annotations

import io
import struct
import sys
import threading
import time
import types
import unittest
from unittest import mock

from pretty_listener import audio_macos as audio_macos_module
from pretty_listener.audio import (
    AUDIO_DEVICE_DISABLED,
    AudioDeviceSelectionError,
    CaptureDevice,
    CaptureDeviceSelection,
    CaptureWorker,
    LinuxPulseAudioBackend,
    PcmFrameNormalizer,
    PulseAudioSource,
    UnsupportedAudioBackend,
    WindowsWasapiBackend,
    WindowsWasapiCaptureWorker,
    _wasapi_default_input_index,
    build_wasapi_capture_devices,
    build_capture_devices,
    create_audio_backend,
    diff_worker_sets,
    parse_pulseaudio_sources,
    select_capture_devices,
)
from pretty_listener.audio_macos import (
    MAC_SYSTEM_AUDIO_KEY,
    MacMicrophoneCaptureWorker,
    MacOSAudioBackend,
    MacSystemAudioCaptureWorker,
    ScreenCaptureKitBridge,
    build_macos_capture_devices,
)
from pretty_listener.models import AudioBatch
from pretty_listener.segmentation import AudioSegmenter, SegmenterConfig


class FakeWorker:
    def __init__(self, device: CaptureDevice) -> None:
        self.device = device
        self.stopped = False

    def stop(self) -> None:
        self.stopped = True


class FakeBackend(LinuxPulseAudioBackend):
    def __init__(self, snapshots: list[dict[str, CaptureDevice]]) -> None:
        super().__init__(reconcile_seconds=0.01)
        self.snapshots = snapshots
        self.started: list[str] = []
        self.failed: set[str] = set()

    def _desired_devices(self) -> dict[str, CaptureDevice]:
        if len(self.snapshots) > 1:
            return self.snapshots.pop(0)
        return self.snapshots[0]

    def _start_worker(self, device: CaptureDevice) -> None:
        if device.name in self.failed:
            self._emit_status(f"Could not start {device.name}: fake failure")
            return
        self._workers[device.name] = FakeWorker(device)  # type: ignore[assignment]
        self.started.append(device.name)


class SelectionFakeBackend(LinuxPulseAudioBackend):
    def __init__(
        self,
        devices: dict[str, CaptureDevice],
        selection: CaptureDeviceSelection,
    ) -> None:
        super().__init__(
            reconcile_seconds=0.01,
            device_selection=selection,
        )
        self.devices = devices
        self.started: list[str] = []

    def _available_devices(self) -> dict[str, CaptureDevice]:
        return self.devices

    def _start_worker(self, device: CaptureDevice) -> None:
        self._workers[device.name] = FakeWorker(device)  # type: ignore[assignment]
        self.started.append(device.name)


class PulseAudioParsingTest(unittest.TestCase):
    def test_parse_and_classify_all_sources(self) -> None:
        output = "\n".join(
            [
                "1\talsa_output.pci.analog-stereo.monitor\tmodule-alsa-card.c\ts16le 2ch 44100Hz\tSUSPENDED",
                "2\talsa_input.pci.analog-stereo\tmodule-alsa-card.c\ts16le 2ch 44100Hz\tSUSPENDED",
                "3\tbluez_source.headset\tmodule-bluez5-device.c\ts16le 1ch 16000Hz\tIDLE",
            ],
        )

        sources = parse_pulseaudio_sources(output)
        devices = build_capture_devices(sources)

        self.assertEqual(3, len(devices))
        self.assertEqual("remote", devices["alsa_output.pci.analog-stereo.monitor"].source)
        self.assertEqual("self", devices["alsa_input.pci.analog-stereo"].source)
        self.assertEqual("self", devices["bluez_source.headset"].source)

    def test_pulseaudio_defaults_are_marked_for_auto_selection(self) -> None:
        sources = [
            PulseAudioSource(1, "mic-a", "driver", "s16le", "IDLE"),
            PulseAudioSource(2, "mic-b", "driver", "s16le", "IDLE"),
            PulseAudioSource(
                3,
                "speaker-a.monitor",
                "driver",
                "s16le",
                "IDLE",
            ),
            PulseAudioSource(
                4,
                "speaker-b.monitor",
                "driver",
                "s16le",
                "IDLE",
            ),
        ]

        devices = build_capture_devices(
            sources,
            default_source_name="mic-b",
            default_sink_name="speaker-b",
        )

        self.assertTrue(devices["mic-b"].is_default)
        self.assertTrue(devices["speaker-b.monitor"].is_default)
        self.assertFalse(devices["mic-a"].is_default)

    def test_worker_set_diff(self) -> None:
        plan = diff_worker_sets(
            current={"old", "same"},
            desired={"new", "same"},
        )

        self.assertEqual({"new"}, plan.start)
        self.assertEqual({"old"}, plan.stop)
        self.assertEqual({"same"}, plan.keep)


class CaptureDeviceSelectionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.devices = {
            "mic-z": CaptureDevice("mic-z", "self"),
            "mic-default": CaptureDevice(
                "mic-default",
                "self",
                is_default=True,
            ),
            "speaker-z": CaptureDevice("speaker-z", "remote", is_loopback=True),
            "speaker-default": CaptureDevice(
                "speaker-default",
                "remote",
                is_loopback=True,
                is_default=True,
            ),
        }

    def test_auto_selects_one_default_per_source(self) -> None:
        selected = select_capture_devices(
            self.devices,
            CaptureDeviceSelection(),
        )

        self.assertEqual({"mic-default", "speaker-default"}, set(selected))
        self.assertEqual("self", selected["mic-default"].source)
        self.assertEqual("remote", selected["speaker-default"].source)

    def test_auto_without_os_default_is_deterministic(self) -> None:
        devices = {
            "mic-z": CaptureDevice("mic-z", "self"),
            "mic-a": CaptureDevice("mic-a", "self"),
            "speaker-z": CaptureDevice("speaker-z", "remote"),
            "speaker-a": CaptureDevice("speaker-a", "remote"),
        }

        selected = select_capture_devices(devices, CaptureDeviceSelection())

        self.assertEqual({"mic-a", "speaker-a"}, set(selected))

    def test_explicit_selection_is_exact(self) -> None:
        selected = select_capture_devices(
            self.devices,
            CaptureDeviceSelection(
                self_device_name="mic-z",
                remote_device_name="speaker-z",
            ),
        )

        self.assertEqual({"mic-z", "speaker-z"}, set(selected))

    def test_explicit_device_from_wrong_source_fails_closed(self) -> None:
        with self.assertRaisesRegex(AudioDeviceSelectionError, "self.*speaker-z"):
            select_capture_devices(
                self.devices,
                CaptureDeviceSelection(
                    self_device_name="speaker-z",
                    remote_device_name=AUDIO_DEVICE_DISABLED,
                ),
            )

    def test_source_can_be_explicitly_disabled(self) -> None:
        selected = select_capture_devices(
            self.devices,
            CaptureDeviceSelection(
                self_device_name=AUDIO_DEVICE_DISABLED,
                remote_device_name="speaker-z",
            ),
        )

        self.assertEqual({"speaker-z"}, set(selected))

    def test_backend_reconcile_starts_only_selected_pair(self) -> None:
        backend = SelectionFakeBackend(self.devices, CaptureDeviceSelection())
        backend._on_batch = lambda batch: None

        backend._reconcile_once()

        self.assertEqual({"mic-default", "speaker-default"}, set(backend.started))
        self.assertEqual({"mic-default", "speaker-default"}, set(backend._workers))

    def test_missing_explicit_device_stops_existing_capture(self) -> None:
        backend = SelectionFakeBackend(self.devices, CaptureDeviceSelection())
        statuses: list[str] = []
        backend._on_batch = lambda batch: None
        backend._on_status = statuses.append
        backend._reconcile_once()
        old_workers = list(backend._workers.values())

        backend._device_selection = CaptureDeviceSelection(
            self_device_name="missing-microphone",
            remote_device_name=AUDIO_DEVICE_DISABLED,
        )
        backend._reconcile_once()

        self.assertEqual({}, backend._workers)
        self.assertTrue(all(worker.stopped for worker in old_workers))
        self.assertTrue(any("unavailable" in status for status in statuses))


class ReconciliationTest(unittest.TestCase):
    def test_reconcile_starts_new_and_stops_removed_workers(self) -> None:
        mic = CaptureDevice("mic", "self")
        monitor = CaptureDevice("monitor", "remote")
        extra = CaptureDevice("extra", "self")
        backend = FakeBackend(
            [
                {"mic": mic, "monitor": monitor},
                {"monitor": monitor, "extra": extra},
            ]
        )
        backend._on_batch = lambda batch: None

        backend._reconcile_once()
        old_mic_worker = backend._workers["mic"]
        backend._reconcile_once()

        self.assertEqual(["mic", "monitor", "extra"], backend.started)
        self.assertTrue(old_mic_worker.stopped)
        self.assertNotIn("mic", backend._workers)
        self.assertIn("monitor", backend._workers)
        self.assertIn("extra", backend._workers)

    def test_failed_worker_does_not_stop_unrelated_workers(self) -> None:
        mic = CaptureDevice("mic", "self")
        failing = CaptureDevice("failing", "remote")
        backend = FakeBackend([{"mic": mic, "failing": failing}])
        backend._on_batch = lambda batch: None
        backend.failed.add("failing")

        backend._reconcile_once()

        self.assertIn("mic", backend._workers)
        self.assertNotIn("failing", backend._workers)
        self.assertEqual(["mic"], backend.started)

    def test_repeated_reconcile_does_not_repeat_same_summary_status(self) -> None:
        mic = CaptureDevice("mic", "self")
        statuses: list[str] = []
        backend = FakeBackend([{"mic": mic}])
        backend._on_batch = lambda batch: None
        backend._on_status = statuses.append

        backend._reconcile_once()
        backend._reconcile_once()

        self.assertEqual(["PulseAudio: 1 inputs, 0 outputs"], statuses)


class FakeWasapiBackend(WindowsWasapiBackend):
    def __init__(self, snapshots: list[dict[str, CaptureDevice]]) -> None:
        super().__init__(reconcile_seconds=0.01)
        self.snapshots = snapshots
        self.started: list[str] = []
        self.failed: set[str] = set()

    def _desired_devices(self) -> dict[str, CaptureDevice]:
        if len(self.snapshots) > 1:
            return self.snapshots.pop(0)
        return self.snapshots[0]

    def _start_worker(self, device: CaptureDevice) -> None:
        if device.name in self.failed:
            self._emit_status(f"Could not start {device.name}: fake failure")
            return
        self._workers[device.name] = FakeWorker(device)  # type: ignore[assignment]
        self.started.append(device.name)


class WindowsWasapiTest(unittest.TestCase):
    def test_wasapi_preflight_checks_dependency_and_host_api(self) -> None:
        calls: list[object] = []

        class FakePyAudio:
            def get_host_api_info_by_type(self, api: object) -> dict[str, str]:
                calls.append(api)
                return {"name": "Windows WASAPI"}

            def terminate(self) -> None:
                calls.append("terminated")

        fake_module = types.SimpleNamespace(paWASAPI=13, PyAudio=FakePyAudio)
        with mock.patch.dict(sys.modules, {"pyaudiowpatch": fake_module}):
            WindowsWasapiBackend()._ensure_wasapi_available()

        self.assertEqual([13, "terminated"], calls)

    def test_wasapi_preflight_reports_missing_dependency(self) -> None:
        original_import = __import__

        def fake_import(name: str, *args: object, **kwargs: object) -> object:
            if name == "pyaudiowpatch":
                raise ImportError("missing")
            return original_import(name, *args, **kwargs)

        with mock.patch("builtins.__import__", side_effect=fake_import):
            with self.assertRaisesRegex(RuntimeError, "PyAudioWPatch is not installed"):
                WindowsWasapiBackend()._ensure_wasapi_available()

    def test_wasapi_start_fails_before_watcher_when_dependency_missing(self) -> None:
        original_import = __import__

        def fake_import(name: str, *args: object, **kwargs: object) -> object:
            if name == "pyaudiowpatch":
                raise ImportError("missing")
            return original_import(name, *args, **kwargs)

        backend = WindowsWasapiBackend()
        with mock.patch("builtins.__import__", side_effect=fake_import):
            with self.assertRaisesRegex(RuntimeError, "PyAudioWPatch is not installed"):
                backend.start(lambda batch: None)

        self.assertIsNone(backend._watcher_thread)

    def test_parse_and_classify_wasapi_devices(self) -> None:
        devices = build_wasapi_capture_devices(
            [
                {
                    "index": 4,
                    "name": "Microphone Array",
                    "maxInputChannels": 2,
                    "defaultSampleRate": 48000.0,
                    "isLoopbackDevice": False,
                },
                {
                    "index": 9,
                    "name": "Speakers [Loopback]",
                    "maxInputChannels": 2,
                    "defaultSampleRate": 44100.0,
                    "isLoopbackDevice": True,
                },
                {
                    "index": 10,
                    "name": "Speakers",
                    "maxInputChannels": 0,
                    "defaultSampleRate": 44100.0,
                    "isLoopbackDevice": False,
                },
            ],
            default_self_index=4,
            default_remote_index=9,
        )

        self.assertEqual(2, len(devices))
        self.assertEqual("self", devices["wasapi:self:4:Microphone Array"].source)
        self.assertEqual(4, devices["wasapi:self:4:Microphone Array"].index)
        self.assertEqual("remote", devices["wasapi:remote:9:Speakers [Loopback]"].source)
        self.assertTrue(devices["wasapi:remote:9:Speakers [Loopback]"].is_loopback)
        self.assertTrue(devices["wasapi:self:4:Microphone Array"].is_default)
        self.assertTrue(devices["wasapi:remote:9:Speakers [Loopback]"].is_default)

    def test_wasapi_default_microphone_never_uses_another_host_api(self) -> None:
        self.assertEqual(
            7,
            _wasapi_default_input_index(
                {"index": 3, "defaultInputDevice": 7},
                {"index": 11, "hostApi": 1},
            ),
        )
        self.assertIsNone(
            _wasapi_default_input_index(
                {"index": 3, "defaultInputDevice": -1},
                {"index": 11, "hostApi": 1},
            )
        )
        self.assertEqual(
            11,
            _wasapi_default_input_index(
                {"index": 3},
                {"index": 11, "hostApi": 3},
            ),
        )

    def test_reconcile_starts_new_and_stops_removed_wasapi_workers(self) -> None:
        mic = CaptureDevice("wasapi:self:1:mic", "self", backend="wasapi")
        output = CaptureDevice("wasapi:remote:2:speakers", "remote", backend="wasapi")
        backend = FakeWasapiBackend(
            [
                {mic.name: mic},
                {output.name: output},
            ]
        )
        backend._on_batch = lambda batch: None

        backend._reconcile_once()
        old_mic_worker = backend._workers[mic.name]
        backend._reconcile_once()

        self.assertEqual([mic.name, output.name], backend.started)
        self.assertTrue(old_mic_worker.stopped)
        self.assertNotIn(mic.name, backend._workers)
        self.assertIn(output.name, backend._workers)

    def test_failed_wasapi_worker_does_not_stop_unrelated_workers(self) -> None:
        mic = CaptureDevice("wasapi:self:1:mic", "self", backend="wasapi")
        failing = CaptureDevice("wasapi:remote:2:speakers", "remote", backend="wasapi")
        backend = FakeWasapiBackend([{mic.name: mic, failing.name: failing}])
        backend._on_batch = lambda batch: None
        backend.failed.add(failing.name)

        backend._reconcile_once()

        self.assertIn(mic.name, backend._workers)
        self.assertNotIn(failing.name, backend._workers)
        self.assertEqual([mic.name], backend.started)

    def test_audio_backend_factory(self) -> None:
        self.assertIsInstance(create_audio_backend("linux"), LinuxPulseAudioBackend)
        self.assertIsInstance(create_audio_backend("win32"), WindowsWasapiBackend)
        self.assertIsInstance(create_audio_backend("darwin"), MacOSAudioBackend)


class FakeMacMicrophoneProvider:
    def __init__(self, snapshots: list[list[dict[str, object]]]) -> None:
        self.snapshots = snapshots

    def list_microphones(self) -> list[dict[str, object]]:
        if len(self.snapshots) > 1:
            return self.snapshots.pop(0)
        return self.snapshots[0]

    def open_recorder(self, *args: object, **kwargs: object) -> object:
        raise AssertionError("recorder is not used by reconciliation tests")


class FakeMacWorker(FakeWorker):
    def start(self) -> None:
        return


class MacAudioTest(unittest.TestCase):
    def test_macos_device_classification_includes_system_audio(self) -> None:
        devices = build_macos_capture_devices(
            [{"id": "mic-id", "name": "Studio Mic"}],
            default_microphone_id="mic-id",
        )

        mic = next(device for device in devices.values() if device.source == "self")
        self.assertEqual("mic-id", mic.backend_id)
        self.assertEqual("coreaudio", mic.backend)
        self.assertTrue(mic.is_default)
        self.assertIn(MAC_SYSTEM_AUDIO_KEY, devices)
        self.assertEqual("remote", devices[MAC_SYSTEM_AUDIO_KEY].source)
        self.assertTrue(devices[MAC_SYSTEM_AUDIO_KEY].is_default)

    def test_macos_reconcile_adds_and_removes_microphones(self) -> None:
        provider = FakeMacMicrophoneProvider(
            [
                [{"id": "first", "name": "First"}],
                [{"id": "second", "name": "Second"}],
            ]
        )
        backend = MacOSAudioBackend(microphone_provider=provider)
        backend._on_batch = lambda batch: None

        def start_fake(device: CaptureDevice) -> None:
            backend._workers[device.name] = FakeMacWorker(device)

        backend._start_worker = start_fake  # type: ignore[method-assign]
        backend._reconcile_once()
        first_name = next(name for name in backend._workers if ":first:" in name)
        first_worker = backend._workers[first_name]
        backend._reconcile_once()

        self.assertTrue(first_worker.stopped)
        self.assertNotIn(first_name, backend._workers)
        self.assertTrue(any(":second:" in name for name in backend._workers))
        self.assertIn(MAC_SYSTEM_AUDIO_KEY, backend._workers)

    def test_screencapturekit_registers_audio_output_type(self) -> None:
        class FakeNSObject:
            @classmethod
            def alloc(cls):  # type: ignore[no-untyped-def]
                return cls()

            def init(self):  # type: ignore[no-untyped-def]
                return self

        class FakeContent:
            def displays(self) -> list[object]:
                return [object()]

        class FakeShareableContent:
            @staticmethod
            def getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
                excluding_desktop: bool,
                on_screen_only: bool,
                completion,
            ) -> None:  # type: ignore[no-untyped-def]
                completion(FakeContent(), None)

        class FakeContentFilter(FakeNSObject):
            def initWithDisplay_excludingWindows_(
                self, display: object, windows: list[object]
            ) -> "FakeContentFilter":
                return self

        class FakeConfiguration(FakeNSObject):
            def __getattr__(self, name: str):  # type: ignore[no-untyped-def]
                if name.startswith("set") and name.endswith("_"):
                    return lambda value: None
                raise AttributeError(name)

        class FakeStream(FakeNSObject):
            latest: "FakeStream | None" = None

            def initWithFilter_configuration_delegate_(
                self, content_filter: object, configuration: object, delegate: object
            ) -> "FakeStream":
                type(self).latest = self
                self.output_type = None
                return self

            def addStreamOutput_type_sampleHandlerQueue_error_(
                self,
                delegate: object,
                output_type: int,
                sample_queue: object,
                error: object,
            ) -> bool:
                self.output_type = output_type
                return True

            def startCaptureWithCompletionHandler_(self, completion) -> None:  # type: ignore[no-untyped-def]
                completion(None)

            def stopCaptureWithCompletionHandler_(self, completion) -> None:  # type: ignore[no-untyped-def]
                completion(None)

        fake_screencapturekit = types.SimpleNamespace(
            SCStreamOutputTypeAudio=7,
            SCShareableContent=FakeShareableContent,
            SCContentFilter=FakeContentFilter,
            SCStreamConfiguration=FakeConfiguration,
            SCStream=FakeStream,
        )
        fake_modules = {
            "CoreAudio": types.SimpleNamespace(),
            "CoreMedia": types.SimpleNamespace(),
            "Foundation": types.SimpleNamespace(NSObject=FakeNSObject),
            "objc": types.SimpleNamespace(super=super),
            "ScreenCaptureKit": fake_screencapturekit,
        }
        bridge = ScreenCaptureKitBridge()
        with (
            mock.patch.dict(sys.modules, fake_modules),
            mock.patch.object(audio_macos_module, "_SCREEN_CAPTURE_OUTPUT_CLASS", None),
        ):
            bridge.start(lambda *args: None)

        self.assertIsNotNone(FakeStream.latest)
        self.assertEqual(7, FakeStream.latest.output_type)
        bridge.stop()


class PcmFrameNormalizerTest(unittest.TestCase):
    def test_antiphase_stereo_keeps_a_voice_channel(self) -> None:
        import numpy as np

        left = np.full(480, 8_000, dtype="<i2")
        right = np.full(480, -8_000, dtype="<i2")
        stereo = np.column_stack([left, right]).astype("<i2")
        normalizer = PcmFrameNormalizer(
            input_sample_rate=16_000,
            input_channels=2,
            output_sample_rate=16_000,
            frame_ms=30,
        )

        frames = normalizer.feed(stereo.tobytes())

        self.assertEqual(1, len(frames))
        output = np.frombuffer(frames[0], dtype="<i2")
        self.assertGreater(float(np.mean(np.abs(output))), 7_000.0)

    def test_one_silent_stereo_side_uses_the_active_channel(self) -> None:
        import numpy as np

        active = np.full(480, 6_000, dtype="<i2")
        silent = np.zeros(480, dtype="<i2")
        normalizer = PcmFrameNormalizer(
            input_sample_rate=16_000,
            input_channels=2,
            output_sample_rate=16_000,
            frame_ms=30,
        )

        frames = normalizer.feed(
            np.column_stack([silent, active]).astype("<i2").tobytes()
        )

        output = np.frombuffer(frames[0], dtype="<i2")
        self.assertAlmostEqual(6_000.0, float(np.mean(output)), delta=1.0)

    def test_active_stereo_side_can_move_from_left_to_right(self) -> None:
        import numpy as np

        active = np.full(480, 6_000, dtype="<i2")
        silent = np.zeros(480, dtype="<i2")
        normalizer = PcmFrameNormalizer(
            input_sample_rate=16_000,
            input_channels=2,
            output_sample_rate=16_000,
            frame_ms=30,
        )

        left_frame = normalizer.feed(
            np.column_stack([active, silent]).astype("<i2").tobytes()
        )[0]
        right_frame = normalizer.feed(
            np.column_stack([silent, active]).astype("<i2").tobytes()
        )[0]

        self.assertAlmostEqual(
            6_000.0,
            float(np.mean(np.frombuffer(left_frame, dtype="<i2"))),
            delta=1.0,
        )
        self.assertAlmostEqual(
            6_000.0,
            float(np.mean(np.frombuffer(right_frame, dtype="<i2"))),
            delta=1.0,
        )

    def test_antiphase_payload_does_not_pin_next_payload_channel(self) -> None:
        import numpy as np

        anti_left = np.full(480, 8_000, dtype="<i2")
        anti_right = np.full(480, -8_000, dtype="<i2")
        next_left = np.full(480, 1_000, dtype="<i2")
        next_right = np.full(480, 7_000, dtype="<i2")
        normalizer = PcmFrameNormalizer(
            input_sample_rate=16_000,
            input_channels=2,
            output_sample_rate=16_000,
            frame_ms=30,
        )

        normalizer.feed(
            np.column_stack([anti_left, anti_right]).astype("<i2").tobytes()
        )
        next_frame = normalizer.feed(
            np.column_stack([next_left, next_right]).astype("<i2").tobytes()
        )[0]

        self.assertAlmostEqual(
            4_000.0,
            float(np.mean(np.frombuffer(next_frame, dtype="<i2"))),
            delta=1.0,
        )

    def test_normal_stereo_is_still_downmixed(self) -> None:
        import numpy as np

        left = np.full(480, 4_000, dtype="<i2")
        right = np.full(480, 2_000, dtype="<i2")
        normalizer = PcmFrameNormalizer(
            input_sample_rate=16_000,
            input_channels=2,
            output_sample_rate=16_000,
            frame_ms=30,
        )

        frames = normalizer.feed(
            np.column_stack([left, right]).astype("<i2").tobytes()
        )

        output = np.frombuffer(frames[0], dtype="<i2")
        self.assertAlmostEqual(3_000.0, float(np.mean(output)), delta=1.0)

    def test_float32_stereo_48khz_to_mono_s16le_16khz_frame(self) -> None:
        import numpy as np

        left = np.linspace(-0.5, 0.5, num=1440, dtype=np.float32)
        right = np.linspace(0.5, -0.5, num=1440, dtype=np.float32)
        stereo = np.column_stack([left, right]).astype(np.float32)
        normalizer = PcmFrameNormalizer(
            input_sample_rate=48_000,
            input_channels=2,
            output_sample_rate=16_000,
            frame_ms=30,
            input_format="float32",
        )

        frames = normalizer.feed(stereo.tobytes())

        self.assertEqual(1, len(frames))
        self.assertEqual(960, len(frames[0]))

    def test_int16_frame_boundaries_are_stable(self) -> None:
        import numpy as np

        samples = np.ones((960, 1), dtype="<i2")
        normalizer = PcmFrameNormalizer(
            input_sample_rate=16_000,
            input_channels=1,
            output_sample_rate=16_000,
            frame_ms=30,
        )

        frames = normalizer.feed(samples.tobytes())

        self.assertEqual(2, len(frames))
        self.assertTrue(all(len(frame) == 960 for frame in frames))

    def test_downsampling_rejects_out_of_band_alias(self) -> None:
        import numpy as np

        input_rate = 48_000
        sample_count = 47_520  # 0.99 s -> exactly 33 output/VAD frames.
        positions = np.arange(sample_count, dtype=np.float64) / input_rate
        in_band = (0.8 * np.sin(2 * np.pi * 1_000 * positions)).astype(np.float32)
        out_of_band = (0.8 * np.sin(2 * np.pi * 12_000 * positions)).astype(
            np.float32
        )

        def normalized_rms(samples: np.ndarray) -> float:
            normalizer = PcmFrameNormalizer(
                input_sample_rate=input_rate,
                input_channels=1,
                output_sample_rate=16_000,
                frame_ms=30,
                input_format="float32",
            )
            frames = normalizer.feed(samples.tobytes()) + normalizer.flush()
            output = np.frombuffer(b"".join(frames), dtype="<i2").astype(np.float64)
            # Exclude the bounded causal-filter startup transient; the steady
            # state is what can alias throughout a live recording.
            output = output[64:-64]
            return float(np.sqrt(np.mean(np.square(output)))) / 32768.0

        self.assertGreater(normalized_rms(in_band), 0.5)
        self.assertLess(normalized_rms(out_of_band), 0.01)

    def test_streaming_resample_has_no_per_callback_count_drift(self) -> None:
        import numpy as np

        normalizer = PcmFrameNormalizer(
            input_sample_rate=48_000,
            input_channels=2,
            output_sample_rate=16_000,
            frame_ms=30,
            input_format="float32",
        )
        callback = np.zeros((1_024, 2), dtype=np.float32).tobytes()
        frames: list[bytes] = []
        for _ in range(450):
            frames.extend(normalizer.feed(callback))
        frames.extend(normalizer.flush())

        # 450 * 1024 / 3 = 153600 samples, exactly 320 VAD frames.
        self.assertEqual(153_600, sum(len(frame) // 2 for frame in frames))

    def test_streaming_resample_is_independent_of_callback_boundaries(self) -> None:
        import numpy as np

        generator = np.random.default_rng(404)
        samples = generator.integers(
            -20_000,
            20_000,
            size=48_000 * 3,
            dtype=np.int16,
        ).astype("<i2")
        payload = samples.tobytes()

        def normalize(chunk_sizes: list[int]) -> bytes:
            normalizer = PcmFrameNormalizer(
                input_sample_rate=48_000,
                input_channels=1,
                output_sample_rate=16_000,
                frame_ms=30,
            )
            frames: list[bytes] = []
            offset = 0
            for chunk_size in chunk_sizes:
                if offset >= len(payload):
                    break
                frames.extend(normalizer.feed(payload[offset : offset + chunk_size]))
                offset += chunk_size
            frames.extend(normalizer.feed(payload[offset:]))
            frames.extend(normalizer.flush())
            return b"".join(frames)

        whole = normalize([len(payload)])
        fragmented = normalize([137, 509, 2_048, 3, 777] * 100)

        self.assertEqual(whole, fragmented)
        self.assertEqual(48_000, len(whole) // 2)

    def test_flush_can_pad_one_final_vad_frame(self) -> None:
        import numpy as np

        normalizer = PcmFrameNormalizer(
            input_sample_rate=48_000,
            input_channels=1,
            output_sample_rate=16_000,
            frame_ms=30,
            input_format="float32",
        )
        self.assertEqual([], normalizer.feed(np.ones(480, dtype=np.float32).tobytes()))

        frames = normalizer.flush(pad=True)

        self.assertEqual(1, len(frames))
        self.assertEqual(960, len(frames[0]))
        self.assertEqual([], normalizer.flush(pad=True))


class CaptureWorkerStopTest(unittest.TestCase):
    @staticmethod
    def _batch() -> AudioBatch:
        return AudioBatch(
            source="self",
            device_name="test-device",
            started_at=1.0,
            ended_at=1.03,
            sample_rate=16_000,
            pcm_bytes=b"\x01\x00" * 480,
        )

    def _capture_linux_pcm(
        self,
        pcm: bytes,
        *,
        read_limit: int | None = None,
        stop_on_last_read: bool = False,
    ) -> list[AudioBatch]:
        delivered: list[AudioBatch] = []
        device = CaptureDevice("linux-mic", "self")
        config = SegmenterConfig(sample_rate=16_000, frame_ms=30)
        worker = CaptureWorker(
            device,
            sample_rate=config.sample_rate,
            channels=1,
            frame_ms=config.frame_ms,
            on_batch=delivered.append,
            on_activity=None,
            on_status=None,
        )
        vad = mock.Mock()
        vad.is_speech.return_value = True
        segmenter = AudioSegmenter(device.source, device.name, vad=vad, config=config)
        process = mock.Mock()
        process.poll.return_value = 0

        with io.BytesIO(pcm) as stream:
            def read(size: int) -> bytes:
                if read_limit is not None:
                    size = min(size, read_limit)
                data = stream.read(size)
                if stop_on_last_read and stream.tell() == len(pcm):
                    worker.request_stop()
                return data

            process.stdout.read.side_effect = read
            worker._read_stream(segmenter, process)
        return delivered

    def test_linux_worker_preserves_partial_pcm_frame(self) -> None:
        pcm = struct.pack("<1600h", *range(1, 1601))
        for read_limit, stop_on_last_read in ((None, False), (None, True), (257, False)):
            with self.subTest(read_limit=read_limit, stop_on_last_read=stop_on_last_read):
                delivered = self._capture_linux_pcm(
                    pcm, read_limit=read_limit, stop_on_last_read=stop_on_last_read
                )

                self.assertEqual(1, len(delivered))
                self.assertEqual(120, delivered[0].duration_ms)
                self.assertEqual(pcm + b"\x00\x00" * 320, delivered[0].pcm_bytes)

    def test_linux_worker_does_not_add_frame_to_aligned_pcm(self) -> None:
        pcm = struct.pack("<1440h", *range(1, 1441))

        delivered = self._capture_linux_pcm(pcm)

        self.assertEqual(1, len(delivered))
        self.assertEqual(90, delivered[0].duration_ms)
        self.assertEqual(pcm, delivered[0].pcm_bytes)

    def test_linux_worker_does_not_emit_batch_for_empty_stream(self) -> None:
        self.assertEqual([], self._capture_linux_pcm(b""))

    def _assert_stop_drains_and_closes_callback(
        self,
        worker,  # type: ignore[no-untyped-def]
        delivered: list[object],
    ) -> None:
        batch = self._batch()
        callback_finished = threading.Event()

        def emit_tail_after_stop() -> None:
            self.assertTrue(worker._stop_event.wait(1.0))
            time.sleep(0.01)
            worker._emit_batch(batch)

        original_callback = worker._batch_callback._callback

        def tracked_callback(value) -> None:  # type: ignore[no-untyped-def]
            original_callback(value)
            callback_finished.set()

        worker._batch_callback._callback = tracked_callback
        thread = threading.Thread(target=emit_tail_after_stop, daemon=True)
        worker._thread = thread
        thread.start()

        worker.stop()

        self.assertTrue(callback_finished.is_set())
        self.assertFalse(thread.is_alive())
        self.assertEqual([batch], delivered)
        self.assertFalse(worker._emit_batch(batch))
        self.assertEqual([batch], delivered)

    def test_linux_stop_drains_tail_before_return_and_rejects_late_callback(self) -> None:
        delivered: list[object] = []
        worker = CaptureWorker(
            CaptureDevice("linux-mic", "self"),
            sample_rate=16_000,
            channels=1,
            frame_ms=30,
            on_batch=delivered.append,
            on_activity=None,
            on_status=None,
        )
        self._assert_stop_drains_and_closes_callback(worker, delivered)

    def test_wasapi_stop_drains_tail_before_return_and_rejects_late_callback(self) -> None:
        delivered: list[object] = []
        worker = WindowsWasapiCaptureWorker(
            CaptureDevice("wasapi:self:1:mic", "self", index=1, backend="wasapi"),
            sample_rate=16_000,
            channels=1,
            frame_ms=30,
            on_batch=delivered.append,
            on_activity=None,
            on_status=None,
        )
        self._assert_stop_drains_and_closes_callback(worker, delivered)

    def test_macos_microphone_stop_drains_tail_before_return(self) -> None:
        delivered: list[object] = []
        worker = MacMicrophoneCaptureWorker(
            CaptureDevice(
                "macos:self:mic:test",
                "self",
                index=1,
                backend_id="mic",
                backend="coreaudio",
            ),
            provider=mock.Mock(),
            on_batch=delivered.append,
            on_activity=None,
            on_status=None,
        )
        self._assert_stop_drains_and_closes_callback(worker, delivered)

    def test_macos_system_stop_drains_tail_before_return(self) -> None:
        delivered: list[object] = []
        worker = MacSystemAudioCaptureWorker(
            CaptureDevice(
                MAC_SYSTEM_AUDIO_KEY,
                "remote",
                backend_id="system",
                is_loopback=True,
                backend="screencapturekit",
            ),
            on_batch=delivered.append,
            on_activity=None,
            on_status=None,
        )
        self._assert_stop_drains_and_closes_callback(worker, delivered)

    def test_linux_worker_terminates_process_created_after_stop_request(self) -> None:
        entered_popen = threading.Event()
        release_popen = threading.Event()

        class FakeStdout:
            def read(self, size: int) -> bytes:
                return b""

        class FakeProcess:
            def __init__(self) -> None:
                self.stdout = FakeStdout()
                self.returncode = None
                self.terminated = False
                self.killed = False

            def poll(self):  # type: ignore[no-untyped-def]
                return self.returncode

            def terminate(self) -> None:
                self.terminated = True
                self.returncode = -15

            def kill(self) -> None:
                self.killed = True
                self.returncode = -9

            def wait(self, timeout=None):  # type: ignore[no-untyped-def]
                return self.returncode

        process = FakeProcess()

        def delayed_popen(*args, **kwargs):  # type: ignore[no-untyped-def]
            entered_popen.set()
            self.assertTrue(release_popen.wait(1.0))
            return process

        class FakeSegmenter:
            detector_warning = None
            frame_bytes = 960
            config = types.SimpleNamespace(frame_seconds=0.03)
            last_activity = None

            def __init__(self, *args, **kwargs) -> None:
                return

            def flush(self):  # type: ignore[no-untyped-def]
                return None

        worker = CaptureWorker(
            CaptureDevice("linux-mic", "self"),
            sample_rate=16_000,
            channels=1,
            frame_ms=30,
            on_batch=lambda batch: None,
            on_activity=None,
            on_status=None,
        )
        with (
            mock.patch("pretty_listener.audio.subprocess.Popen", side_effect=delayed_popen),
            mock.patch("pretty_listener.audio.AudioSegmenter", FakeSegmenter),
        ):
            worker.start()
            self.assertTrue(entered_popen.wait(1.0))
            worker.request_stop()
            release_popen.set()
            worker.stop()

        self.assertTrue(process.terminated or process.killed)
        self.assertFalse(worker.is_alive())

    def test_linux_watcher_does_not_publish_late_subscribe_process(self) -> None:
        entered_popen = threading.Event()
        release_popen = threading.Event()

        class FakeProcess:
            def __init__(self) -> None:
                self.stdout = object()
                self.returncode = None
                self.terminated = False
                self.killed = False

            def poll(self):  # type: ignore[no-untyped-def]
                return self.returncode

            def terminate(self) -> None:
                self.terminated = True
                self.returncode = -15

            def kill(self) -> None:
                self.killed = True
                self.returncode = -9

            def wait(self, timeout=None):  # type: ignore[no-untyped-def]
                return self.returncode

        process = FakeProcess()

        def delayed_popen(*args, **kwargs):  # type: ignore[no-untyped-def]
            entered_popen.set()
            self.assertTrue(release_popen.wait(1.0))
            return process

        backend = LinuxPulseAudioBackend(reconcile_seconds=60)
        backend._reconcile_once = mock.Mock()  # type: ignore[method-assign]
        with mock.patch(
            "pretty_listener.audio.subprocess.Popen",
            side_effect=delayed_popen,
        ):
            watcher = threading.Thread(target=backend._watch_devices, daemon=True)
            watcher.start()
            self.assertTrue(entered_popen.wait(1.0))
            backend._stop_event.set()
            release_popen.set()
            watcher.join(timeout=1.0)

        self.assertFalse(watcher.is_alive())
        self.assertIsNone(backend._subscribe_process)
        self.assertTrue(process.terminated or process.killed)


class BackendStopOrderingTest(unittest.TestCase):
    def test_all_routes_receive_stop_request_before_any_join(self) -> None:
        for backend in (
            LinuxPulseAudioBackend(),
            WindowsWasapiBackend(),
            MacOSAudioBackend(microphone_provider=mock.Mock()),
        ):
            events: list[str] = []

            class OrderedWorker:
                def __init__(self, name: str) -> None:
                    self.device = CaptureDevice(name, "self")

                def request_stop(self) -> None:
                    events.append(f"request:{self.device.name}")

                def stop(self) -> None:
                    self.assert_all_requested()
                    events.append(f"join:{self.device.name}")

                @staticmethod
                def assert_all_requested() -> None:
                    if len([event for event in events if event.startswith("request:")]) != 2:
                        raise AssertionError("a worker joined before both stop requests")

            backend._workers = {  # type: ignore[attr-defined]
                "first": OrderedWorker("first"),
                "second": OrderedWorker("second"),
            }
            backend.stop()

            self.assertEqual(
                ["request:first", "request:second", "join:first", "join:second"],
                events,
            )

    def test_reconcile_requests_all_removed_routes_before_any_join(self) -> None:
        for backend in (
            LinuxPulseAudioBackend(),
            WindowsWasapiBackend(),
            MacOSAudioBackend(microphone_provider=mock.Mock()),
        ):
            events: list[str] = []

            class OrderedWorker:
                def __init__(self, name: str) -> None:
                    self.device = CaptureDevice(name, "self")

                def request_stop(self) -> None:
                    events.append(f"request:{self.device.name}")

                def stop(self) -> None:
                    if len(
                        [event for event in events if event.startswith("request:")]
                    ) != 2:
                        raise AssertionError(
                            "reconcile joined a route before both stop requests"
                        )
                    events.append(f"join:{self.device.name}")

            backend._workers = {  # type: ignore[attr-defined]
                "first": OrderedWorker("first"),
                "second": OrderedWorker("second"),
            }
            backend._desired_devices = lambda: {}  # type: ignore[method-assign]

            backend._reconcile_once()  # type: ignore[attr-defined]

            self.assertEqual(
                ["request:first", "request:second", "join:first", "join:second"],
                events,
            )


class MacSystemAudioDrainTest(unittest.TestCase):
    def test_bridge_native_wait_is_interruptible_by_stop(self) -> None:
        bridge = ScreenCaptureKitBridge()
        native_completion = threading.Event()
        result: list[bool] = []
        waiter = threading.Thread(
            target=lambda: result.append(
                bridge._wait_for_native_completion(
                    native_completion,
                    timeout=5.0,
                )
            ),
            daemon=True,
        )

        waiter.start()
        bridge.request_stop()
        waiter.join(timeout=0.5)

        self.assertFalse(waiter.is_alive())
        self.assertEqual([False], result)

    def test_failed_bridge_start_still_releases_native_resources(self) -> None:
        bridge = mock.Mock()
        bridge.start.side_effect = RuntimeError("start failed")
        worker = MacSystemAudioCaptureWorker(
            CaptureDevice(MAC_SYSTEM_AUDIO_KEY, "remote"),
            on_batch=lambda batch: None,
            on_activity=None,
            on_status=None,
            bridge_factory=lambda: bridge,
        )

        worker._capture_loop()

        bridge.stop.assert_called_once_with()

    def test_failed_segmenter_init_stops_bridge_and_reports_error(self) -> None:
        bridge = mock.Mock()
        device = CaptureDevice(MAC_SYSTEM_AUDIO_KEY, "remote")
        batches: list[AudioBatch] = []
        statuses: list[str] = []
        worker = MacSystemAudioCaptureWorker(
            device,
            on_batch=batches.append,
            on_activity=None,
            on_status=statuses.append,
            bridge_factory=lambda: bridge,
        )

        error = RuntimeError("speech detector failed")
        with mock.patch.object(audio_macos_module, "AudioSegmenter", side_effect=error):
            worker._capture_loop()

        bridge.start.assert_called_once()
        bridge.stop.assert_called_once_with()
        self.assertEqual(1, len(statuses))
        self.assertIn(device.name, statuses[0])
        self.assertIn(str(error), statuses[0])
        self.assertEqual([], batches)

    def test_stopped_worker_drains_queued_pcm_and_normalizer_tail(self) -> None:
        import numpy as np

        bridge = mock.Mock()
        batches: list[AudioBatch] = []
        processed_frames: list[bytes] = []

        class FakeSegmenter:
            last_activity = None
            config = types.SimpleNamespace(frame_seconds=0.03)

            def __init__(self, *args, **kwargs) -> None:
                return

            def process_frame(self, frame: bytes, started_at: float):  # type: ignore[no-untyped-def]
                processed_frames.append(frame)
                return None

            def flush(self) -> AudioBatch:
                bridge.stop.assert_called_once_with()
                return AudioBatch(
                    source="remote",
                    device_name=MAC_SYSTEM_AUDIO_KEY,
                    started_at=1.0,
                    ended_at=1.03,
                    sample_rate=16_000,
                    pcm_bytes=b"".join(processed_frames),
                )

        worker = MacSystemAudioCaptureWorker(
            CaptureDevice(MAC_SYSTEM_AUDIO_KEY, "remote"),
            on_batch=batches.append,
            on_activity=None,
            on_status=None,
            bridge_factory=lambda: bridge,
        )
        worker._queue.put_nowait(
            (
                np.ones((480, 2), dtype=np.float32).tobytes(),
                48_000,
                2,
                "float32",
            )
        )
        worker.request_stop()

        with mock.patch("pretty_listener.audio_macos.AudioSegmenter", FakeSegmenter):
            worker._capture_loop()

        self.assertTrue(worker._queue.empty())
        self.assertEqual(1, len(processed_frames))
        self.assertEqual(960, len(processed_frames[0]))
        self.assertEqual(processed_frames, [batch.pcm_bytes for batch in batches])


if __name__ == "__main__":
    unittest.main()
