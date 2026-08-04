from __future__ import annotations

import unittest
from unittest import mock

from pretty_listener.neural_voiceprint import _SharedWeSpeakerSession


class NeuralVoiceprintTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old_state = (
            _SharedWeSpeakerSession._session,
            _SharedWeSpeakerSession._numpy,
            _SharedWeSpeakerSession._load_error,
            _SharedWeSpeakerSession._load_error_at,
        )
        _SharedWeSpeakerSession._session = None
        _SharedWeSpeakerSession._numpy = None
        _SharedWeSpeakerSession._load_error = None
        _SharedWeSpeakerSession._load_error_at = None

    def tearDown(self) -> None:
        (
            _SharedWeSpeakerSession._session,
            _SharedWeSpeakerSession._numpy,
            _SharedWeSpeakerSession._load_error,
            _SharedWeSpeakerSession._load_error_at,
        ) = self._old_state

    def test_temporary_load_failure_is_retried_after_cooldown(self) -> None:
        with (
            mock.patch(
                "pretty_listener.neural_voiceprint._resolve_model_path",
                side_effect=RuntimeError("temporary failure"),
            ) as resolve_model,
            mock.patch(
                "pretty_listener.neural_voiceprint.time.monotonic",
                side_effect=[10.0, 11.0, 50.0, 50.0],
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "temporary failure"):
                _SharedWeSpeakerSession.session()
            with self.assertRaisesRegex(RuntimeError, "temporary failure"):
                _SharedWeSpeakerSession.session()
            with self.assertRaisesRegex(RuntimeError, "temporary failure"):
                _SharedWeSpeakerSession.session()

        self.assertEqual(2, resolve_model.call_count)


if __name__ == "__main__":
    unittest.main()
