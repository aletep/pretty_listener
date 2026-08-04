from __future__ import annotations

import sys
import types
import unittest
from unittest import mock

from pretty_listener.audio import (
    CaptureDevice,
    LinuxPulseAudioBackend,
    PcmFrameNormalizer,
    UnsupportedAudioBackend,
    WindowsWasapiBackend,
    build_wasapi_capture_devices,
    build_capture_devices,
    create_audio_backend,
    diff_worker_sets,
    parse_pulseaudio_sources,
)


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


class PulseAudioParsingTest(unittest.TestCase):
    def test_parse_and_classify_all_sources(self) -> None:
        output = "\n".join(
            [
                "1\talsa_output.pci.analog-stereo.monitor\tmodule-alsa-card.c\ts16le 2ch 44100Hz\tSUSPENDED",
                "2\talsa_input.pci.analog-stereo\tmodule-alsa-card.c\ts16le 2ch 44100Hz\tSUSPENDED",
                "3\tbluez_source.headset\tmodule-bluez5-device.c\ts16le 1ch 16000Hz\tIDLE",
            ]
        )

        sources = parse_pulseaudio_sources(output)
        devices = build_capture_devices(sources)

        self.assertEqual(3, len(devices))
        self.assertEqual("remote", devices["alsa_output.pci.analog-stereo.monitor"].source)
        self.assertEqual("self", devices["alsa_input.pci.analog-stereo"].source)
        self.assertEqual("self", devices["bluez_source.headset"].source)

    def test_worker_set_diff(self) -> None:
        plan = diff_worker_sets(
            current={"old", "same"},
            desired={"new", "same"},
        )

        self.assertEqual({"new"}, plan.start)
        self.assertEqual({"old"}, plan.stop)
        self.assertEqual({"same"}, plan.keep)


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
            ]
        )

        self.assertEqual(2, len(devices))
        self.assertEqual("self", devices["wasapi:self:4:Microphone Array"].source)
        self.assertEqual(4, devices["wasapi:self:4:Microphone Array"].index)
        self.assertEqual("remote", devices["wasapi:remote:9:Speakers [Loopback]"].source)
        self.assertTrue(devices["wasapi:remote:9:Speakers [Loopback]"].is_loopback)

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
        self.assertIsInstance(create_audio_backend("darwin"), UnsupportedAudioBackend)


class PcmFrameNormalizerTest(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
