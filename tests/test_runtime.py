from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from pretty_listener import cli, runtime


class RuntimeTest(unittest.TestCase):
    def test_entrypoint_freezes_multiprocessing_before_cli_import(self) -> None:
        source = (
            Path(__file__).resolve().parents[1]
            / "src"
            / "pretty_listener"
            / "__main__.py"
        ).read_text(encoding="utf-8")

        self.assertLess(
            source.index("multiprocessing.freeze_support()"),
            source.index("from pretty_listener.cli import main"),
        )

    def test_bundled_tool_precedes_system_path(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            tool = root / "bin" / "ffmpeg"
            tool.parent.mkdir()
            tool.write_bytes(b"binary")
            with mock.patch.object(runtime, "bundle_root", return_value=root):
                self.assertEqual(tool, runtime.bundled_tool_path("ffmpeg"))

    def test_application_icon_is_available_to_source_runtime(self) -> None:
        icon = runtime.app_icon_path()

        self.assertTrue(icon.is_file())
        self.assertEqual("pretty-listener.png", icon.name)

    def test_build_capabilities_reads_frozen_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "build-capabilities.json").write_text(
                json.dumps(
                    {
                        "platform": "macos",
                        "architecture": "arm64",
                        "audio_backend": "CoreAudio + ScreenCaptureKit",
                        "builtin_summary_accelerator": "metal",
                        "bundled_ffmpeg": True,
                        "bundled_ffprobe": True,
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.object(runtime, "bundle_root", return_value=root):
                capabilities = runtime.build_capabilities()

        self.assertEqual("metal", capabilities.builtin_summary_accelerator)
        self.assertEqual("arm64", capabilities.architecture)

    def test_cli_sets_data_dir_before_self_test_import(self) -> None:
        report = mock.Mock(success=True)
        report.to_dict.return_value = {"success": True}
        with tempfile.TemporaryDirectory() as temp_dir:
            with (
                mock.patch.dict(os.environ, {}, clear=False),
                mock.patch(
                    "pretty_listener.self_test.run_self_test", return_value=report
                ),
            ):
                exit_code = cli.main(["--self-test", "--data-dir", temp_dir])

                self.assertEqual(0, exit_code)
                self.assertEqual(
                    str(Path(temp_dir).resolve()),
                    os.environ["PRETTY_LISTENER_DATA_DIR"],
                )

    def test_cli_writes_self_test_report(self) -> None:
        report = mock.Mock(success=True)
        report.to_dict.return_value = {"success": True, "frozen": True}
        with tempfile.TemporaryDirectory() as temp_dir:
            report_path = Path(temp_dir) / "report.json"
            with mock.patch(
                "pretty_listener.self_test.run_self_test", return_value=report
            ):
                exit_code = cli.main(
                    ["--self-test", "--self-test-report", str(report_path)]
                )

            self.assertEqual(0, exit_code)
            self.assertTrue(json.loads(report_path.read_text())["success"])

    def test_cli_does_not_fail_when_windowed_executable_has_no_stdout(self) -> None:
        with mock.patch.object(sys, "stdout", None):
            exit_code = cli.main(["--version"])

        self.assertEqual(0, exit_code)
