from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

from pretty_listener import config


class PlatformConfigTest(unittest.TestCase):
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

    def test_available_memory_dispatches_to_windows_helper(self) -> None:
        with (
            mock.patch.object(config.sys, "platform", "win32"),
            mock.patch.object(config, "_windows_available_memory_mb", return_value=1234),
        ):
            self.assertEqual(1234, config.available_memory_mb())


if __name__ == "__main__":
    unittest.main()
