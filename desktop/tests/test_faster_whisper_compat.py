from __future__ import annotations

import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from pretty_listener import faster_whisper_compat


class FasterWhisperCompatTest(unittest.TestCase):
    def test_frozen_av_stub_is_import_only_and_rejects_real_pyav(self) -> None:
        missing = object()
        previous_av = sys.modules.pop("av", missing)
        try:
            with mock.patch.object(
                faster_whisper_compat.runtime,
                "is_frozen",
                return_value=True,
            ):
                self.assertTrue(faster_whisper_compat.install_frozen_av_stub())
                stub = sys.modules["av"]
                self.assertTrue(faster_whisper_compat.frozen_av_stub_active())
                with self.assertRaisesRegex(RuntimeError, "PyAV is deliberately"):
                    _ = stub.open

                sys.modules["av"] = types.ModuleType("av")
                with self.assertRaisesRegex(RuntimeError, "real PyAV"):
                    faster_whisper_compat.install_frozen_av_stub()
        finally:
            sys.modules.pop("av", None)
            if previous_av is not missing:
                sys.modules["av"] = previous_av

    def test_decoder_streams_float32_pcm_from_verified_ffmpeg(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "audio.wav"
            source.write_bytes(b"wav")
            ffmpeg = root / "ffmpeg"
            ffmpeg.write_bytes(b"binary")
            expected = np.array([-0.5, 0.0, 0.75], dtype="<f4")
            completed = subprocess.CompletedProcess(
                args=[],
                returncode=0,
                stdout=expected.tobytes(),
                stderr=b"",
            )
            with (
                mock.patch.object(
                    faster_whisper_compat.runtime,
                    "bundled_tool_path",
                    return_value=ffmpeg,
                ),
                mock.patch.object(
                    faster_whisper_compat.runtime,
                    "is_frozen",
                    return_value=False,
                ),
                mock.patch.object(
                    faster_whisper_compat.subprocess,
                    "run",
                    return_value=completed,
                ) as run,
            ):
                actual = faster_whisper_compat.decode_audio_with_bundled_ffmpeg(
                    source
                )

        np.testing.assert_array_equal(expected, actual)
        command = run.call_args.args[0]
        self.assertEqual(str(ffmpeg), command[0])
        self.assertIn("pcm_f32le", command)
        self.assertIn("pipe:1", command)
        self.assertFalse(run.call_args.kwargs["check"])

    def test_frozen_decoder_rejects_ffmpeg_outside_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            bundle = root / "bundle"
            bundle.mkdir()
            source = bundle / "audio.wav"
            source.write_bytes(b"wav")
            system_ffmpeg = root / "system-ffmpeg"
            system_ffmpeg.write_bytes(b"binary")
            with (
                mock.patch.object(
                    faster_whisper_compat.runtime,
                    "bundled_tool_path",
                    return_value=system_ffmpeg,
                ),
                mock.patch.object(
                    faster_whisper_compat.runtime,
                    "bundle_root",
                    return_value=bundle,
                ),
                mock.patch.object(
                    faster_whisper_compat.runtime,
                    "is_frozen",
                    return_value=True,
                ),
                self.assertRaisesRegex(RuntimeError, "bundled FFmpeg"),
            ):
                faster_whisper_compat.decode_audio_with_bundled_ffmpeg(source)

    def test_model_adapter_never_passes_a_path_to_faster_whisper(self) -> None:
        delegate = mock.Mock()
        delegate.transcribe.return_value = ("segments", "info")
        pcm = np.array([0.25, -0.25], dtype=np.float32)
        decoder = mock.Mock(return_value=pcm)
        model = faster_whisper_compat.BundledFfmpegWhisperModel(
            delegate,
            decoder=decoder,
        )

        result = model.transcribe("recording.wav", language="ru")

        self.assertEqual(("segments", "info"), result)
        decoder.assert_called_once_with("recording.wav")
        delegate.transcribe.assert_called_once_with(pcm, language="ru")


if __name__ == "__main__":
    unittest.main()
