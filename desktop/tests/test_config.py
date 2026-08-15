from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

from pretty_listener import config


class PlatformConfigTest(unittest.TestCase):
    def test_transcription_model_catalog_has_parakeet_as_default(self) -> None:
        self.assertEqual(
            ("tiny", "base", "small", "medium", "turbo", "parakeet", "large"),
            config.MODEL_CHOICES,
        )
        self.assertEqual("parakeet", config.DEFAULT_MODEL_SIZE)
        self.assertEqual("turbo", config.DEFAULT_LIVE_MODEL_SIZE)
        self.assertEqual(
            ("tiny", "base", "small", "medium", "turbo", "large"),
            config.LIVE_MODEL_CHOICES,
        )
        self.assertNotIn("parakeet", config.LIVE_MODEL_CHOICES)

        parakeet = config.transcription_model_spec("parakeet")
        self.assertEqual("Parakeet TDT v3 Q8", parakeet.label)
        self.assertEqual(config.TRANSCRIPTION_BACKEND_NEMO_SPEECH, parakeet.backend)
        self.assertFalse(parakeet.supports_cuda)
        self.assertEqual(1_400, config.transcription_model_memory_mb("parakeet"))
        self.assertEqual(700, config.transcription_model_download_mb("parakeet"))

    def test_unknown_transcription_model_spec_falls_back_to_default(self) -> None:
        self.assertEqual(
            config.transcription_model_spec(),
            config.transcription_model_spec("not-a-model"),
        )

    def test_windows_data_dir_uses_local_app_data(self) -> None:
        with (
            mock.patch.object(config.sys, "platform", "win32"),
            mock.patch.dict(config.os.environ, {"LOCALAPPDATA": "C:/Users/me/AppData/Local"}),
        ):
            self.assertEqual(
                Path("C:/Users/me/AppData/Local") / "Pretty Listener",
                config.data_dir(),
            )

    def test_linux_data_dir_keeps_xdg_behavior(self) -> None:
        with (
            mock.patch.object(config.sys, "platform", "linux"),
            mock.patch.dict(config.os.environ, {"XDG_DATA_HOME": "/tmp/data"}),
        ):
            self.assertEqual(Path("/tmp/data") / "pretty_listener", config.data_dir())

    def test_macos_data_dir_uses_application_support(self) -> None:
        with (
            mock.patch.object(config.sys, "platform", "darwin"),
            mock.patch.object(config.Path, "home", return_value=Path("/Users/me")),
            mock.patch.dict(config.os.environ, {}, clear=True),
        ):
            self.assertEqual(
                Path("/Users/me/Library/Application Support/Pretty Listener"),
                config.data_dir(),
            )

    def test_data_dir_environment_override_has_priority(self) -> None:
        with mock.patch.dict(
            config.os.environ,
            {"PRETTY_LISTENER_DATA_DIR": "/tmp/isolated-pretty-listener"},
            clear=True,
        ):
            self.assertEqual(
                Path("/tmp/isolated-pretty-listener"),
                config.data_dir(),
            )

    def test_available_memory_dispatches_to_windows_helper(self) -> None:
        with (
            mock.patch.object(config.sys, "platform", "win32"),
            mock.patch.object(config, "_windows_available_memory_mb", return_value=1234),
        ):
            self.assertEqual(1234, config.available_memory_mb())

    def test_macos_available_memory_parses_vm_stat(self) -> None:
        output = """Mach Virtual Memory Statistics: (page size of 4096 bytes)\nPages free: 1000.\nPages inactive: 2000.\nPages speculative: 500.\n"""
        completed = mock.Mock(returncode=0, stdout=output)
        with mock.patch.object(config.subprocess, "run", return_value=completed):
            self.assertEqual(13, config._macos_available_memory_mb())


if __name__ == "__main__":
    unittest.main()
