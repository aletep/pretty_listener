from __future__ import annotations

import unittest
import random
import struct

from pretty_listener.live_session import (
    BoundedLiveBatchScheduler,
    LiveBatchEnvelope,
    LiveEchoGuard,
    LiveSession,
    LiveSessionState,
)
from pretty_listener.models import AudioBatch


def batch(
    source: str = "self",
    device_name: str | None = "mic",
    started_at: float = 0.0,
) -> AudioBatch:
    return AudioBatch(
        source=source,  # type: ignore[arg-type]
        device_name=device_name,
        started_at=started_at,
        ended_at=started_at + 1.0,
        sample_rate=16_000,
        pcm_bytes=b"\x00\x00",
    )


def envelope(
    sequence: int,
    *,
    session_id: str = "session-1",
    source: str = "self",
    device_name: str | None = "mic",
) -> LiveBatchEnvelope:
    return LiveBatchEnvelope(
        session_id=session_id,
        sequence=sequence,
        batch=batch(source, device_name, float(sequence)),
        captured_at=float(sequence),
    )


def audio_batch(
    source: str,
    samples: list[int],
    *,
    started_at: float,
    device_name: str,
    sample_rate: int = 16_000,
) -> AudioBatch:
    return AudioBatch(
        source=source,  # type: ignore[arg-type]
        device_name=device_name,
        started_at=started_at,
        ended_at=started_at + (len(samples) / sample_rate),
        sample_rate=sample_rate,
        pcm_bytes=struct.pack(f"<{len(samples)}h", *samples),
    )


class LiveSessionTest(unittest.TestCase):
    def test_stop_tail_is_accepted_until_capture_reports_stopped(self) -> None:
        session = LiveSession()
        session_id = session.start("session-1")
        first = session.push(session_id, batch(started_at=0.0), captured_at=1.0)

        session.begin_stop(session_id)
        tail = session.push(session_id, batch(started_at=2.0), captured_at=2.0)
        session.capture_stopped(session_id)
        too_late = session.push(session_id, batch(started_at=3.0), captured_at=3.0)

        self.assertIsNotNone(first)
        self.assertIsNotNone(tail)
        self.assertIsNone(too_late)
        self.assertEqual((first, tail), session.drain_ingress(session_id))
        self.assertEqual(LiveSessionState.DRAINING, session.state)
        self.assertEqual(1, session.rejected_closed)

    def test_stale_capture_from_previous_session_is_rejected(self) -> None:
        session = LiveSession()
        old_id = session.start("old")
        session.abort(old_id)
        new_id = session.start("new")

        self.assertIsNone(session.push(old_id, batch()))
        accepted = session.push(new_id, batch())

        self.assertIsNotNone(accepted)
        self.assertEqual(1, session.rejected_stale)
        self.assertEqual((accepted,), session.drain_ingress(new_id))

    def test_sequences_are_monotonic_per_source_and_device(self) -> None:
        session = LiveSession()
        session_id = session.start("session")

        mic_one = session.push(session_id, batch("self", "same"))
        remote_one = session.push(session_id, batch("remote", "same"))
        mic_two = session.push(session_id, batch("self", "same"))

        self.assertEqual(1, mic_one.sequence)  # type: ignore[union-attr]
        self.assertEqual(1, remote_one.sequence)  # type: ignore[union-attr]
        self.assertEqual(2, mic_two.sequence)  # type: ignore[union-attr]

    def test_finish_requires_draining_empty_ingress_and_idle_scheduler(self) -> None:
        session = LiveSession()
        session_id = session.start("session")
        session.push(session_id, batch())
        session.begin_stop(session_id)
        session.capture_stopped(session_id)

        with self.assertRaisesRegex(RuntimeError, "still has"):
            session.finish(session_id, scheduler_idle=True)
        session.drain_ingress(session_id)
        with self.assertRaisesRegex(RuntimeError, "still has"):
            session.finish(session_id, scheduler_idle=False)

        session.finish(session_id, scheduler_idle=True)
        self.assertEqual(LiveSessionState.IDLE, session.state)
        self.assertIsNone(session.session_id)


class BoundedLiveBatchSchedulerTest(unittest.TestCase):
    def test_one_active_plus_two_pending_and_explicit_overflow(self) -> None:
        scheduler = BoundedLiveBatchScheduler("session-1", max_pending_per_device=2)
        items = [envelope(index) for index in range(1, 5)]

        results = [scheduler.offer(item) for item in items]

        self.assertEqual(
            ["dispatched", "queued", "queued", "queue_full"],
            [result.reason for result in results],
        )
        self.assertEqual(1, scheduler.active_count)
        self.assertEqual(2, scheduler.pending_count)
        self.assertEqual(2, scheduler.stats.peak_pending_for_device)
        self.assertEqual(1, scheduler.stats.overflow)

    def test_completion_preserves_per_device_fifo(self) -> None:
        scheduler = BoundedLiveBatchScheduler("session-1")
        first, second, third = (envelope(index) for index in range(1, 4))
        scheduler.offer(first)
        scheduler.offer(second)
        scheduler.offer(third)

        self.assertEqual(second, scheduler.complete(first))
        self.assertEqual(third, scheduler.complete(second))
        self.assertIsNone(scheduler.complete(third))
        self.assertTrue(scheduler.is_idle)
        self.assertEqual(3, scheduler.stats.completed)

    def test_duplicate_sequence_is_idempotently_rejected(self) -> None:
        scheduler = BoundedLiveBatchScheduler("session-1")
        original = envelope(1)
        duplicate = envelope(1)

        self.assertTrue(scheduler.offer(original).accepted)
        result = scheduler.offer(duplicate)

        self.assertFalse(result.accepted)
        self.assertEqual("duplicate", result.reason)
        self.assertEqual(1, scheduler.stats.duplicates)
        self.assertEqual(0, scheduler.pending_count)

    def test_stale_session_is_rejected_without_consuming_sequence(self) -> None:
        scheduler = BoundedLiveBatchScheduler("session-1")
        stale = envelope(1, session_id="old")
        current = envelope(1)

        self.assertEqual("stale_session", scheduler.offer(stale).reason)
        self.assertEqual("dispatched", scheduler.offer(current).reason)
        self.assertEqual(1, scheduler.stats.stale)

    def test_self_and_remote_with_same_name_have_independent_queues(self) -> None:
        scheduler = BoundedLiveBatchScheduler("session-1")
        own = envelope(1, source="self", device_name="same")
        speakers = envelope(1, source="remote", device_name="same")

        own_result = scheduler.offer(own)
        speakers_result = scheduler.offer(speakers)

        self.assertEqual("dispatched", own_result.reason)
        self.assertEqual("dispatched", speakers_result.reason)
        self.assertEqual(2, scheduler.active_count)
        self.assertEqual(own, scheduler.active_for("self", "same"))
        self.assertEqual(speakers, scheduler.active_for("remote", "same"))

    def test_wrong_completion_does_not_advance_queue(self) -> None:
        scheduler = BoundedLiveBatchScheduler("session-1")
        first = envelope(1)
        second = envelope(2)
        scheduler.offer(first)
        scheduler.offer(second)

        with self.assertRaisesRegex(RuntimeError, "active"):
            scheduler.complete(second)

        self.assertEqual(first, scheduler.active_for("self", "mic"))
        self.assertEqual(1, scheduler.pending_count)


class LiveEchoGuardTest(unittest.TestCase):
    @staticmethod
    def _noise(seed: int, count: int = 24_000) -> list[int]:
        generator = random.Random(seed)
        return [generator.randint(-12_000, 12_000) for _ in range(count)]

    def test_delayed_gain_scaled_remote_echo_is_marked(self) -> None:
        guard = LiveEchoGuard()
        remote_samples = self._noise(1)
        self_samples = [round(sample * 0.35) for sample in remote_samples]
        remote = audio_batch(
            "remote",
            remote_samples,
            started_at=10.0,
            device_name="loopback",
        )
        leaked = audio_batch(
            "self",
            self_samples,
            started_at=10.12,
            device_name="mic",
        )

        guard.observe(remote)
        decision = guard.observe(leaked)

        self.assertTrue(decision.is_echo)
        self.assertTrue(decision.should_drop)
        self.assertGreaterEqual(decision.correlation or 0.0, 0.99)
        self.assertAlmostEqual(0.12, decision.lag_seconds or 0.0, places=2)
        self.assertEqual("loopback", decision.remote_device_name)

    def test_non_grid_boundary_aligned_digital_duplicate_is_marked(self) -> None:
        guard = LiveEchoGuard()
        remote_samples = self._noise(101)
        self_samples = [round(sample * 0.35) for sample in remote_samples]
        guard.observe(
            audio_batch(
                "remote",
                remote_samples,
                started_at=10.0,
                device_name="loopback",
            )
        )

        decision = guard.observe(
            audio_batch(
                "self",
                self_samples,
                started_at=10.123,
                device_name="mic",
            )
        )

        self.assertTrue(decision.is_echo)
        self.assertAlmostEqual(0.123, decision.lag_seconds or 0.0, places=6)
        self.assertLessEqual(decision.residual_ratio or 1.0, 0.005)

    def test_independent_self_and_remote_overlap_is_preserved(self) -> None:
        guard = LiveEchoGuard()
        remote = audio_batch(
            "remote",
            self._noise(1),
            started_at=10.0,
            device_name="loopback",
        )
        own_voice = audio_batch(
            "self",
            self._noise(2),
            started_at=10.1,
            device_name="mic",
        )

        guard.observe(remote)
        decision = guard.observe(own_voice)

        self.assertFalse(decision.is_echo)
        self.assertFalse(decision.should_drop)
        self.assertLess(decision.correlation or 1.0, 0.2)

    def test_remote_echo_mixed_with_quiet_own_voice_is_preserved(self) -> None:
        guard = LiveEchoGuard()
        remote_samples = self._noise(11)
        own_samples = self._noise(12)
        mixed_samples = [
            round(remote * 0.4 + own * 0.1)
            for remote, own in zip(remote_samples, own_samples, strict=True)
        ]
        guard.observe(
            audio_batch(
                "remote",
                remote_samples,
                started_at=10.0,
                device_name="loopback",
            )
        )

        decision = guard.observe(
            audio_batch(
                "self",
                mixed_samples,
                started_at=10.12,
                device_name="mic",
            )
        )

        # Correlation alone would classify this as echo, but the fitted echo
        # leaves a material residual which may contain the local speaker.
        self.assertGreater(decision.correlation or 0.0, 0.92)
        self.assertGreater(decision.residual_ratio or 0.0, 0.15)
        self.assertFalse(decision.is_echo)
        self.assertFalse(decision.should_drop)

    def test_remote_echo_mixed_with_very_quiet_own_voice_is_preserved(self) -> None:
        guard = LiveEchoGuard()
        remote_samples = self._noise(111)
        own_samples = self._noise(112)
        mixed_samples = [
            round(remote * 0.4 + own * 0.01)
            for remote, own in zip(remote_samples, own_samples, strict=True)
        ]
        guard.observe(
            audio_batch(
                "remote",
                remote_samples,
                started_at=10.0,
                device_name="loopback",
            )
        )

        decision = guard.observe(
            audio_batch(
                "self",
                mixed_samples,
                started_at=10.12,
                device_name="mic",
            )
        )

        self.assertGreater(decision.residual_ratio or 0.0, 0.005)
        self.assertFalse(decision.is_echo)
        self.assertFalse(decision.should_drop)

    def test_echo_prefix_followed_by_own_voice_is_preserved(self) -> None:
        guard = LiveEchoGuard()
        sample_rate = 16_000
        remote_samples = self._noise(21, count=sample_rate * 10)
        own_samples = self._noise(22, count=sample_rate * 7)
        microphone_samples = [
            round(sample * 0.4) for sample in remote_samples[: sample_rate * 3]
        ] + own_samples
        guard.observe(
            audio_batch(
                "remote",
                remote_samples,
                started_at=10.0,
                device_name="loopback",
            )
        )

        decision = guard.observe(
            audio_batch(
                "self",
                microphone_samples,
                started_at=10.12,
                device_name="mic",
            )
        )

        self.assertGreaterEqual(decision.coverage_ratio or 0.0, 0.99)
        self.assertFalse(decision.is_echo)
        self.assertFalse(decision.should_drop)

    def test_silence_is_preserved_even_when_waveforms_are_identical(self) -> None:
        guard = LiveEchoGuard()
        samples = [0] * 16_000
        guard.observe(
            audio_batch(
                "remote",
                samples,
                started_at=1.0,
                device_name="loopback",
            )
        )

        decision = guard.observe(
            audio_batch(
                "self",
                samples,
                started_at=1.1,
                device_name="mic",
            )
        )

        self.assertFalse(decision.is_echo)
        self.assertIsNone(decision.correlation)

    def test_short_matching_audio_is_preserved(self) -> None:
        guard = LiveEchoGuard(min_compare_seconds=0.4)
        samples = self._noise(3, count=3_200)
        guard.observe(
            audio_batch(
                "remote",
                samples,
                started_at=1.0,
                device_name="loopback",
            )
        )

        decision = guard.observe(
            audio_batch(
                "self",
                samples,
                started_at=1.1,
                device_name="mic",
            )
        )

        self.assertFalse(decision.is_echo)

    def test_remote_batches_are_never_marked_as_echo(self) -> None:
        guard = LiveEchoGuard()
        remote = audio_batch(
            "remote",
            self._noise(4),
            started_at=1.0,
            device_name="loopback",
        )

        decision = guard.observe(remote)

        self.assertFalse(decision.is_echo)
        self.assertEqual(1, guard.remote_batch_count)


if __name__ == "__main__":
    unittest.main()
