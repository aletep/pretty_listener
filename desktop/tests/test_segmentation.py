from __future__ import annotations

import struct
import unittest
from unittest import mock

from pretty_listener.segmentation import (
    AudioSegmenter,
    SegmenterConfig,
    SileroStreamingVad,
    SpeechDecision,
    WebRtcSpeechDetector,
    normalized_pcm_rms,
)
from pretty_listener.speaker_turns import (
    SpeakerTurnAnalyzer,
    _find_speech_regions_with_detector,
    find_media_speech_regions,
    find_speech_regions,
)
from pretty_listener.config import (
    MIN_VOICE_RMS,
    SELF_VOICE_RMS_MARGIN,
    SILENCE_END_MS,
    SILERO_SILENCE_THRESHOLD,
    SILERO_SPEECH_THRESHOLD,
)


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


class SequenceSpeechDetector:
    def __init__(
        self,
        probabilities: list[float],
        speech_threshold: float = 0.5,
        silence_threshold: float = 0.35,
    ) -> None:
        self.probabilities = probabilities
        self.speech_threshold = speech_threshold
        self.silence_threshold = silence_threshold
        self.index = 0
        self.state = False

    def process_frame(
        self, frame: bytes, sample_rate: int, sample_width_bytes: int
    ) -> SpeechDecision:
        if self.index >= len(self.probabilities):
            probability = self.probabilities[-1] if self.probabilities else 0.0
        else:
            probability = self.probabilities[self.index]
        self.index += 1

        if self.state:
            if probability < self.silence_threshold:
                self.state = False
        elif probability >= self.speech_threshold:
            self.state = True

        return SpeechDecision(
            is_speech=self.state,
            speech_probability=probability,
            rms_level=normalized_pcm_rms(frame, sample_width_bytes),
        )


class AudioSegmenterTest(unittest.TestCase):
    def test_webrtc_fallback_records_speech_already_present_at_capture_start(self) -> None:
        config = SegmenterConfig()
        with mock.patch(
            "pretty_listener.segmentation.WebRtcVad",
            return_value=SequenceVad([True] * 100),
        ):
            detector = WebRtcSpeechDetector("self")
        segmenter = AudioSegmenter("self", speech_detector=detector, config=config)
        frame = pcm_frame(config, 2_000)

        for index in range(100):
            segmenter.process_frame(frame, index * config.frame_seconds)
        batch = segmenter.flush()

        self.assertIsNotNone(batch)
        self.assertEqual(3_000, batch.duration_ms)
        self.assertIsNone(detector._noise_floor)

    def test_webrtc_rejected_speech_does_not_raise_background_noise_floor(self) -> None:
        config = SegmenterConfig()
        with mock.patch(
            "pretty_listener.segmentation.WebRtcVad",
            return_value=SequenceVad([False] + [True] * 101),
        ):
            detector = WebRtcSpeechDetector("self")

        detector.process_frame(pcm_frame(config, 500), config.sample_rate, 2)
        for _ in range(100):
            decision = detector.process_frame(
                pcm_frame(config, 800), config.sample_rate, 2
            )
            self.assertFalse(decision.is_speech)
        recovered = detector.process_frame(
            pcm_frame(config, 1_200), config.sample_rate, 2
        )

        self.assertTrue(recovered.is_speech)
        self.assertAlmostEqual(500 / 32768, detector._noise_floor)

    def test_media_vad_uses_offline_calibrated_thresholds(self) -> None:
        with mock.patch(
            "pretty_listener.speaker_turns.find_speech_regions",
            return_value=[(0.0, 1.0)],
        ) as finder:
            regions = find_media_speech_regions(b"pcm", 16_000, 2)

        self.assertEqual([(0.0, 1.0)], regions)
        self.assertEqual(90, finder.call_args.kwargs["start_ms"])
        self.assertEqual(
            0.35,
            finder.call_args.kwargs["silero_speech_threshold"],
        )
        self.assertEqual(
            0.15,
            finder.call_args.kwargs["silero_silence_threshold"],
        )

    def test_offline_vad_ignores_single_silent_frame_inside_speech(self) -> None:
        detector = SequenceSpeechDetector(
            ([0.9] * 10) + [0.0] + ([0.9] * 10) + ([0.0] * 12)
        )
        frame_bytes = 16_000 * 30 // 1000 * 2
        pcm = struct.pack("<h", 1_000) * (frame_bytes // 2) * 33

        regions = _find_speech_regions_with_detector(pcm, 16_000, 2, detector)

        self.assertEqual(1, len(regions))
        self.assertLessEqual(regions[0][0], 0.15)
        self.assertGreater(regions[0][1], 0.6)

    def test_offline_vad_rejects_speech_below_minimum_duration(self) -> None:
        sample_rate = 16_000
        pcm = struct.pack("<h", 2_000) * (sample_rate * 249 // 1_000)

        regions = find_speech_regions(
            pcm, sample_rate, speech_detector=SequenceSpeechDetector([0.9])
        )

        self.assertEqual([], regions)

    def test_offline_vad_keeps_exact_minimum_duration_after_silence(self) -> None:
        sample_rate = 16_000
        silence = b"\x00\x00" * (sample_rate * 270 // 1_000)
        speech_samples = sample_rate * 100 // 1_000
        for samples_to_remove, expected_count in ((0, 1), (1, 0)):
            with self.subTest(samples_to_remove=samples_to_remove):
                signal = struct.pack("<h", 2_000) * (speech_samples - samples_to_remove)
                with mock.patch(
                    "pretty_listener.speaker_turns.SileroStreamingVad",
                    return_value=SequenceSpeechDetector([0.0] * 9 + [0.9]),
                ):
                    regions = find_media_speech_regions(silence + signal, sample_rate)

                self.assertEqual(expected_count, len(regions))
                if regions:
                    self.assertAlmostEqual(0.120, regions[0][0])
                    self.assertAlmostEqual(0.370, regions[0][1])

    def test_offline_vad_preserves_pcm_to_end_of_recording(self) -> None:
        sample_rate = 16_000
        analyzer = SpeakerTurnAnalyzer(
            voiceprint_extractor=lambda pcm, rate, width: None,
            speech_region_finder=find_media_speech_regions,
        )
        for duration_ms in (250, 255, 270, 281):
            with self.subTest(duration_ms=duration_ms):
                pcm = struct.pack("<h", 2_000) * (sample_rate * duration_ms // 1_000)
                with mock.patch(
                    "pretty_listener.speaker_turns.SileroStreamingVad",
                    return_value=SequenceSpeechDetector([0.9]),
                ):
                    turns = analyzer.analyze(pcm, sample_rate, "remote", 0.0)

                self.assertEqual(1, len(turns))
                self.assertEqual(0.0, turns[0].started_at)
                self.assertAlmostEqual(duration_ms / 1_000, turns[0].ended_at)
                self.assertEqual(pcm, turns[0].pcm_bytes)

    def test_offline_vad_energy_fallback_preserves_incomplete_final_frame(self) -> None:
        sample_rate = 16_000
        silence = b"\x00\x00" * (sample_rate * 500 // 1_000)
        signal = struct.pack("<h", 2_000) * (sample_rate * 555 // 1_000)
        with (
            mock.patch(
                "pretty_listener.speaker_turns.SileroStreamingVad",
                side_effect=RuntimeError("Silero unavailable"),
            ),
            mock.patch(
                "pretty_listener.speaker_turns.WebRtcSpeechDetector",
                side_effect=RuntimeError("WebRTC unavailable"),
            ),
        ):
            regions = find_media_speech_regions(silence + signal, sample_rate)

        self.assertEqual(1, len(regions))
        self.assertAlmostEqual(0.500, regions[0][0])
        self.assertAlmostEqual(1.055, regions[0][1])

    def test_offline_vad_ignores_silence_with_incomplete_final_frame(self) -> None:
        sample_rate = 16_000
        pcm = b"\x00\x00" * (sample_rate * 555 // 1_000)

        regions = find_speech_regions(
            pcm, sample_rate, speech_detector=SequenceSpeechDetector([0.0])
        )

        self.assertEqual([], regions)

    def test_continuous_live_speech_is_flushed_at_max_segment_duration(self) -> None:
        config = SegmenterConfig(
            sample_rate=16_000,
            frame_ms=30,
            pre_roll_ms=30,
            silence_end_ms=3_000,
            start_voiced_frames=1,
            max_segment_ms=120,
        )
        segmenter = AudioSegmenter(
            "remote",
            speech_detector=SequenceSpeechDetector([0.9] * 10),
            config=config,
        )
        frame = pcm_frame(config, 2_000)

        batches = [
            segmenter.process_frame(frame, index * config.frame_seconds)
            for index in range(4)
        ]

        completed = [batch for batch in batches if batch is not None]
        self.assertEqual(1, len(completed))
        self.assertEqual(120, completed[0].duration_ms)

    def test_max_segment_duration_preserves_speech_until_flush(self) -> None:
        config = SegmenterConfig(start_voiced_frames=3)
        for tail_frames in range(4):
            with self.subTest(tail_frames=tail_frames):
                frame_count = 1_000 + tail_frames
                segmenter = AudioSegmenter(
                    "remote", vad=SequenceVad([True] * frame_count), config=config
                )
                frames = [pcm_frame(config, index + 1) for index in range(frame_count)]
                completed = []
                for index, frame in enumerate(frames):
                    batch = segmenter.process_frame(
                        frame, index * config.frame_seconds
                    )
                    if batch is not None:
                        completed.append(batch)

                self.assertEqual([30_000], [batch.duration_ms for batch in completed])
                tail = segmenter.flush()
                if tail_frames:
                    self.assertIsNotNone(tail)
                    self.assertEqual(tail_frames * config.frame_ms, tail.duration_ms)
                    self.assertAlmostEqual(completed[0].ended_at, tail.started_at)
                    completed.append(tail)
                else:
                    self.assertIsNone(tail)

                self.assertEqual(
                    b"".join(frames), b"".join(batch.pcm_bytes for batch in completed)
                )
                self.assertIsNone(segmenter.flush())

    def test_max_segment_duration_requires_fresh_speech_after_pause(self) -> None:
        config = SegmenterConfig(start_voiced_frames=3)
        for voiced_frames in (999, 1_000):
            with self.subTest(voiced_frames=voiced_frames):
                decisions = [True] * voiced_frames + [False]
                segmenter = AudioSegmenter(
                    "remote", vad=SequenceVad(decisions + [True]), config=config
                )
                voice = pcm_frame(config, 2_000)
                silence = pcm_frame(config, 0)
                completed = []
                for index, is_speech in enumerate(decisions):
                    batch = segmenter.process_frame(
                        voice if is_speech else silence, index * config.frame_seconds
                    )
                    if batch is not None:
                        completed.append(batch)

                self.assertEqual([30_000], [batch.duration_ms for batch in completed])
                self.assertIsNone(
                    segmenter.process_frame(voice, len(decisions) * config.frame_seconds)
                )
                self.assertIsNone(segmenter.flush())

    def test_max_segment_duration_flush_clears_continuation(self) -> None:
        config = SegmenterConfig(start_voiced_frames=3)
        segmenter = AudioSegmenter(
            "remote", vad=SequenceVad([True] * 1_001), config=config
        )
        frame = pcm_frame(config, 2_000)

        for index in range(1_000):
            batch = segmenter.process_frame(frame, index * config.frame_seconds)

        self.assertIsNotNone(batch)
        self.assertIsNone(segmenter.flush())
        self.assertIsNone(segmenter.process_frame(frame, 30.0))
        self.assertIsNone(segmenter.flush())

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

    def test_default_silence_limit_is_one_and_a_half_seconds(self) -> None:
        self.assertEqual(1_500, SILENCE_END_MS)

    def test_silence_limit_rounds_up_to_a_complete_frame(self) -> None:
        config = SegmenterConfig(frame_ms=30, silence_end_ms=1_000)

        self.assertEqual(34, config.silence_end_frames)
        self.assertGreaterEqual(
            config.silence_end_frames * config.frame_ms,
            config.silence_end_ms,
        )

    def test_default_voice_rms_gate_filters_quiet_vad_false_positives(self) -> None:
        self.assertEqual(0.01, MIN_VOICE_RMS)
        self.assertEqual(0.02, SELF_VOICE_RMS_MARGIN)
        self.assertEqual(0.5, SILERO_SPEECH_THRESHOLD)
        self.assertEqual(0.35, SILERO_SILENCE_THRESHOLD)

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

    def test_high_rms_low_speech_probability_does_not_start_recording(self) -> None:
        config = SegmenterConfig(
            sample_rate=16_000,
            frame_ms=30,
            pre_roll_ms=60,
            silence_end_ms=90,
            start_voiced_frames=2,
        )
        frame = pcm_frame(config, 8000)
        detector = SequenceSpeechDetector([0.1] * 10)
        segmenter = AudioSegmenter("self", speech_detector=detector, config=config)

        batches = [
            segmenter.process_frame(frame, i * config.frame_seconds) for i in range(10)
        ]

        self.assertTrue(all(batch is None for batch in batches))
        self.assertIsNotNone(segmenter.last_activity)
        self.assertFalse(segmenter.last_activity.is_voice)
        self.assertEqual(0.1, segmenter.last_activity.speech_probability)

    def test_low_probability_counts_as_silence_after_voice(self) -> None:
        config = SegmenterConfig(
            sample_rate=16_000,
            frame_ms=30,
            pre_roll_ms=60,
            silence_end_ms=90,
            start_voiced_frames=2,
        )
        loud_frame = pcm_frame(config, 3000)
        detector = SequenceSpeechDetector([0.7, 0.7, 0.1, 0.1, 0.1])
        segmenter = AudioSegmenter("self", speech_detector=detector, config=config)

        self.assertIsNone(segmenter.process_frame(loud_frame, 0.0))
        self.assertIsNone(segmenter.process_frame(loud_frame, config.frame_seconds))

        batch = None
        for i in range(config.silence_end_frames):
            batch = segmenter.process_frame(
                loud_frame, (i + 2) * config.frame_seconds
            )

        self.assertIsNotNone(batch)
        self.assertFalse(segmenter.last_activity.is_voice)
        self.assertEqual(100, segmenter.last_activity.progress_percent)

    def test_probability_hysteresis_prevents_flicker(self) -> None:
        config = SegmenterConfig(
            sample_rate=16_000,
            frame_ms=30,
            pre_roll_ms=60,
            silence_end_ms=90,
            start_voiced_frames=2,
        )
        frame = pcm_frame(config, 3000)
        detector = SequenceSpeechDetector([0.7, 0.45, 0.4, 0.34, 0.2])
        segmenter = AudioSegmenter("remote", speech_detector=detector, config=config)

        self.assertIsNone(segmenter.process_frame(frame, 0.0))
        self.assertTrue(segmenter.last_activity.is_voice)
        self.assertIsNone(segmenter.process_frame(frame, config.frame_seconds))
        self.assertTrue(segmenter.last_activity.is_voice)
        self.assertIsNone(segmenter.process_frame(frame, 2 * config.frame_seconds))
        self.assertTrue(segmenter.last_activity.is_voice)
        self.assertIsNone(segmenter.process_frame(frame, 3 * config.frame_seconds))
        self.assertFalse(segmenter.last_activity.is_voice)

    def test_silero_smoke_returns_valid_probability(self) -> None:
        config = SegmenterConfig()
        detector = SileroStreamingVad()
        frame = b"\x00" * config.frame_bytes
        decision = detector.process_frame(frame, config.sample_rate, config.sample_width_bytes)
        self.assertGreaterEqual(decision.speech_probability, 0.0)
        self.assertLessEqual(decision.speech_probability, 1.0)

    def test_default_detector_falls_back_to_webrtc_when_silero_fails(self) -> None:
        with mock.patch(
            "pretty_listener.segmentation.SileroStreamingVad",
            side_effect=RuntimeError("boom"),
        ):
            segmenter = AudioSegmenter("remote")

        self.assertIsNotNone(segmenter.detector_warning)
        self.assertIn("WebRTC fallback", segmenter.detector_warning)

    def test_native_webrtc_adapter_works_without_pkg_resources_wrapper(self) -> None:
        from pretty_listener.segmentation import _NativeWebRtcVad

        vad = _NativeWebRtcVad(2)
        silence = b"\x00" * (16_000 * 30 // 1000 * 2)

        self.assertFalse(vad.is_speech(silence, 16_000))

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
