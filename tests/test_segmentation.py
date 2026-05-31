from __future__ import annotations

import struct
import unittest

from pretty_listener.segmentation import AudioSegmenter, SegmenterConfig
from pretty_listener.config import MIN_VOICE_RMS, SELF_VOICE_RMS_MARGIN, SILENCE_END_MS


def pcm_frame(config: SegmenterConfig, sample: int) -> bytes:
    sample_count = config.frame_bytes // 2
    return struct.pack("<h", sample) * sample_count


class SequenceVad:
    def __init__(self, values: list[bool]) -> None:
        self.values = values
        self.index = 0

    def is_speech(self, frame: bytes, sample_rate: int) -> bool:
        if self.index >= len(self.values):
            return False
        value = self.values[self.index]
        self.index += 1
        return value


class AudioSegmenterTest(unittest.TestCase):
    def test_silence_produces_no_batch(self) -> None:
        config = SegmenterConfig(
            sample_rate=16_000,
            frame_ms=30,
            pre_roll_ms=300,
            silence_end_ms=5_000,
            start_voiced_frames=3,
        )
        frame = b"\x00" * config.frame_bytes
        segmenter = AudioSegmenter("self", vad=SequenceVad([False] * 200), config=config)

        batches = [
            segmenter.process_frame(frame, i * config.frame_seconds) for i in range(200)
        ]

        self.assertTrue(all(batch is None for batch in batches))
        self.assertIsNone(segmenter.flush())

    def test_default_silence_limit_is_three_seconds(self) -> None:
        self.assertEqual(3_000, SILENCE_END_MS)

    def test_default_voice_rms_gate_filters_quiet_vad_false_positives(self) -> None:
        self.assertEqual(0.01, MIN_VOICE_RMS)
        self.assertEqual(0.02, SELF_VOICE_RMS_MARGIN)

    def test_speech_then_three_seconds_silence_produces_one_batch(self) -> None:
        config = SegmenterConfig(
            sample_rate=16_000,
            frame_ms=30,
            pre_roll_ms=300,
            silence_end_ms=3_000,
            start_voiced_frames=3,
        )
        frame = pcm_frame(config, 3000)
        voice_frames = 20
        silence_frames = config.silence_end_frames
        vad = SequenceVad([True] * voice_frames + [False] * silence_frames)
        segmenter = AudioSegmenter("remote", vad=vad, config=config)

        batches = []
        for i in range(voice_frames + silence_frames):
            batch = segmenter.process_frame(frame, i * config.frame_seconds)
            if batch is not None:
                batches.append(batch)

        self.assertEqual(1, len(batches))
        batch = batches[0]
        self.assertEqual("remote", batch.source)
        self.assertEqual(config.sample_rate, batch.sample_rate)
        self.assertGreater(len(batch.pcm_bytes), 0)
        self.assertAlmostEqual(
            (voice_frames + silence_frames) * config.frame_seconds,
            batch.ended_at,
            places=6,
        )

    def test_activity_progress_resets_on_voice_and_fills_during_silence(self) -> None:
        config = SegmenterConfig(
            sample_rate=16_000,
            frame_ms=30,
            pre_roll_ms=60,
            silence_end_ms=3_000,
            start_voiced_frames=2,
        )
        frame = pcm_frame(config, 3000)
        silence_frames = config.silence_end_frames
        vad = SequenceVad([True, True] + [False] * silence_frames)
        segmenter = AudioSegmenter(
            "remote",
            device_name="monitor",
            vad=vad,
            config=config,
        )

        self.assertIsNone(segmenter.process_frame(frame, 0.0))
        self.assertIsNone(segmenter.process_frame(frame, config.frame_seconds))
        self.assertIsNotNone(segmenter.last_activity)
        self.assertEqual(0, segmenter.last_activity.progress_percent)
        self.assertTrue(segmenter.last_activity.is_voice)

        for i in range(silence_frames // 2):
            timestamp = (i + 2) * config.frame_seconds
            self.assertIsNone(segmenter.process_frame(frame, timestamp))

        self.assertIsNotNone(segmenter.last_activity)
        self.assertEqual(50, segmenter.last_activity.progress_percent)
        self.assertFalse(segmenter.last_activity.is_voice)

        batch = None
        for i in range(silence_frames // 2, silence_frames):
            timestamp = (i + 2) * config.frame_seconds
            batch = segmenter.process_frame(frame, timestamp)

        self.assertIsNotNone(batch)
        self.assertIsNotNone(segmenter.last_activity)
        self.assertEqual(100, segmenter.last_activity.progress_percent)
        self.assertEqual("monitor", batch.device_name)

    def test_low_rms_vad_true_counts_as_silence_after_voice(self) -> None:
        config = SegmenterConfig(
            sample_rate=16_000,
            frame_ms=30,
            pre_roll_ms=60,
            silence_end_ms=90,
            start_voiced_frames=2,
            min_voice_rms=0.01,
            self_voice_rms_margin=0.02,
        )
        loud_frame = pcm_frame(config, 3000)
        quiet_frame = pcm_frame(config, 10)
        vad = SequenceVad([False, False, True, True, True, True, True])
        segmenter = AudioSegmenter("self", vad=vad, config=config)

        self.assertIsNone(segmenter.process_frame(quiet_frame, 0.0))
        self.assertIsNone(segmenter.process_frame(quiet_frame, config.frame_seconds))
        self.assertIsNone(segmenter.process_frame(loud_frame, 2 * config.frame_seconds))
        self.assertIsNone(segmenter.process_frame(loud_frame, 3 * config.frame_seconds))

        batch = None
        for i in range(config.silence_end_frames):
            batch = segmenter.process_frame(
                quiet_frame, (i + 4) * config.frame_seconds
            )

        self.assertIsNotNone(batch)
        self.assertFalse(segmenter.last_activity.is_voice)
        self.assertEqual(100, segmenter.last_activity.progress_percent)

    def test_sources_can_overlap_independently(self) -> None:
        config = SegmenterConfig(
            sample_rate=16_000,
            frame_ms=30,
            pre_roll_ms=300,
            silence_end_ms=90,
            start_voiced_frames=2,
            self_voice_rms_margin=0.0,
        )
        frame = pcm_frame(config, 3000)
        self_segmenter = AudioSegmenter(
            "self", vad=SequenceVad([True, True, False, False, False]), config=config
        )
        remote_segmenter = AudioSegmenter(
            "remote", vad=SequenceVad([False, True, True, False, False, False]), config=config
        )

        self_batches = []
        remote_batches = []
        for i in range(6):
            timestamp = i * config.frame_seconds
            if i < 5:
                batch = self_segmenter.process_frame(frame, timestamp)
                if batch is not None:
                    self_batches.append(batch)
            batch = remote_segmenter.process_frame(frame, timestamp)
            if batch is not None:
                remote_batches.append(batch)

        self.assertEqual(1, len(self_batches))
        self.assertEqual(1, len(remote_batches))
        self.assertEqual("self", self_batches[0].source)
        self.assertEqual("remote", remote_batches[0].source)
        self.assertLessEqual(self_batches[0].started_at, remote_batches[0].ended_at)
        self.assertLessEqual(remote_batches[0].started_at, self_batches[0].ended_at)


if __name__ == "__main__":
    unittest.main()
