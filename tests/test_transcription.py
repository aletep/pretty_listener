from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pretty_listener.models import AudioBatch, TranscriptionResult
from pretty_listener.transcription import TranscriptionService, _write_temp_wav


def fake_transcribe(
    batch: AudioBatch, model_size: str, device: str, compute_type: str
) -> TranscriptionResult:
    return TranscriptionResult(
        source=batch.source,
        started_at=batch.started_at,
        ended_at=batch.ended_at,
        recognized_at=3.0,
        language="en",
        language_probability=1.0,
        text=f"{model_size}/{device}/{compute_type}",
        device_name=batch.device_name,
    )


class TranscriptionTest(unittest.TestCase):
    def test_service_uses_mocked_worker(self) -> None:
        service = TranscriptionService(
            model_size="small",
            device="cpu",
            compute_type="int8",
            max_workers=1,
            transcribe_fn=fake_transcribe,
        )
        batch = AudioBatch(
            source="self",
            started_at=1.0,
            ended_at=2.0,
            sample_rate=16_000,
            pcm_bytes=b"\x00" * 960,
            device_name="mic",
        )

        try:
            result = service.submit(batch).result(timeout=3)
        finally:
            service.stop()

        self.assertEqual("small/cpu/int8", result.text)
        self.assertEqual("self", result.source)
        self.assertEqual("mic", result.device_name)

    def test_temp_wav_can_be_removed_after_worker_finishes(self) -> None:
        batch = AudioBatch(
            source="remote",
            started_at=1.0,
            ended_at=2.0,
            sample_rate=16_000,
            pcm_bytes=b"\x00" * 960,
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir) / "segment.wav"
            with mock.patch("tempfile.NamedTemporaryFile") as named_temp:
                handle = mock.Mock()
                handle.name = str(temp_path)
                named_temp.return_value = handle
                path = _write_temp_wav(batch)

            self.assertTrue(path.exists())
            path.unlink(missing_ok=True)
            self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
