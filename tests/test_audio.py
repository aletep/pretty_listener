from __future__ import annotations

import unittest

from pretty_listener.audio import (
    CaptureDevice,
    LinuxPulseAudioBackend,
    build_capture_devices,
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

        self.assertEqual(["Listening: 1 inputs, 0 outputs"], statuses)


if __name__ == "__main__":
    unittest.main()
