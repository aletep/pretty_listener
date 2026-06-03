from __future__ import annotations

import math
import unittest

from pretty_listener.voiceprint import (
    EMBEDDING_VERSION,
    cosine_similarity,
    extract_voiceprint,
)


class VoiceprintTest(unittest.TestCase):
    def test_embedding_version_is_v2(self) -> None:
        self.assertEqual("2", EMBEDDING_VERSION)

    def test_silence_does_not_create_voiceprint(self) -> None:
        pcm = bytes(16000 * 2)

        self.assertIsNone(extract_voiceprint(pcm, 16000))

    def test_short_audio_does_not_create_voiceprint(self) -> None:
        pcm = _synthetic_voice(150.0, seconds=0.5)

        self.assertIsNone(extract_voiceprint(pcm, 16000))

    def test_tone_creates_normalized_deterministic_voiceprint(self) -> None:
        pcm = _synthetic_voice(220.0)

        first = extract_voiceprint(pcm, 16000)
        second = extract_voiceprint(pcm, 16000)

        self.assertIsNotNone(first)
        self.assertEqual(first, second)
        self.assertEqual(len(first), 64)
        self.assertAlmostEqual(cosine_similarity(first, first), 1.0, places=5)

    def test_male_like_and_female_like_signals_are_separated(self) -> None:
        male_like = extract_voiceprint(_synthetic_voice(125.0), 16000)
        female_like = extract_voiceprint(_synthetic_voice(240.0), 16000)

        self.assertIsNotNone(male_like)
        self.assertIsNotNone(female_like)
        self.assertLess(cosine_similarity(male_like, female_like), 0.9)

    def test_cosine_similarity_rejects_mismatched_vectors(self) -> None:
        self.assertEqual(-1.0, cosine_similarity([1.0, 0.0], [1.0]))
        self.assertEqual(-1.0, cosine_similarity([], []))


def _synthetic_voice(fundamental_hz: float, seconds: float = 1.2) -> bytes:
    sample_rate = 16000
    samples = []
    total_samples = int(sample_rate * seconds)
    fade_samples = int(sample_rate * 0.05)
    for index in range(total_samples):
        t = index / sample_rate
        fade_in = min(1.0, index / fade_samples)
        fade_out = min(1.0, (total_samples - index) / fade_samples)
        envelope = min(fade_in, fade_out)
        value = (
            0.65 * math.sin(2.0 * math.pi * fundamental_hz * t)
            + 0.28 * math.sin(2.0 * math.pi * fundamental_hz * 2.0 * t)
            + 0.14 * math.sin(2.0 * math.pi * fundamental_hz * 3.0 * t)
        )
        samples.append(
            int(max(-0.9, min(0.9, value * envelope)) * 12000).to_bytes(
                2,
                "little",
                signed=True,
            )
        )
    return b"".join(samples)


if __name__ == "__main__":
    unittest.main()
