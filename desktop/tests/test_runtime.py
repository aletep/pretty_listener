from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

from pretty_listener import cli, runtime


class RuntimeTest(unittest.TestCase):
    def test_entrypoint_freezes_multiprocessing_before_cli_import(self) -> None:
        source = (
            Path(__file__).resolve().parents[1]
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
                        "source_revision": "abcdef0123456789" * 2 + "abcdef01",
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.object(runtime, "bundle_root", return_value=root):
                capabilities = runtime.build_capabilities()

        self.assertEqual("metal", capabilities.builtin_summary_accelerator)
        self.assertEqual("arm64", capabilities.architecture)
        self.assertEqual(
            "abcdef0123456789" * 2 + "abcdef01",
            capabilities.source_revision,
        )
        self.assertEqual(
            capabilities.source_revision,
            capabilities.to_dict()["source_revision"],
        )

    def test_summary_accelerator_probe_requires_cuda_backend_library(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            package_dir = Path(temp_dir) / "llama_cpp"
            library_dir = package_dir / "lib"
            library_dir.mkdir(parents=True)
            module = types.ModuleType("llama_cpp")
            module.__file__ = str(package_dir / "__init__.py")
            module.llama_supports_gpu_offload = lambda: True
            with (
                mock.patch.dict(sys.modules, {"llama_cpp": module}),
                mock.patch.object(sys, "platform", "linux"),
            ):
                self.assertEqual("cpu", runtime.probe_builtin_summary_accelerator())
                (library_dir / "libggml-cuda.so").write_bytes(b"native")
                self.assertEqual("cuda", runtime.probe_builtin_summary_accelerator())

    def test_summary_accelerator_probe_supports_headless_cuda_build(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            package_dir = Path(temp_dir) / "llama_cpp"
            library_dir = package_dir / "lib"
            library_dir.mkdir(parents=True)
            (library_dir / "libggml-cuda.so").write_bytes(b"native")
            module = types.ModuleType("llama_cpp")
            module.__file__ = str(package_dir / "__init__.py")
            module.llama_supports_gpu_offload = lambda: False
            with (
                mock.patch.dict(sys.modules, {"llama_cpp": module}),
                mock.patch.object(sys, "platform", "linux"),
            ):
                self.assertEqual("cuda", runtime.probe_builtin_summary_accelerator())

    def test_source_capabilities_follow_installed_cuda_llama_binary(self) -> None:
        with (
            mock.patch.object(runtime, "is_frozen", return_value=False),
            mock.patch.object(
                runtime,
                "probe_builtin_summary_accelerator",
                return_value="cuda",
            ),
        ):
            capabilities = runtime.build_capabilities()

        self.assertEqual("cuda", capabilities.builtin_summary_accelerator)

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

    def test_cli_verifies_community_install_and_prints_json(self) -> None:
        report = {
            "ready": True,
            "model_revision": "pinned-revision",
            "reasons": [],
        }
        stdout = mock.Mock()
        with tempfile.TemporaryDirectory() as temp_dir:
            report_path = Path(temp_dir) / "community.json"
            with (
                mock.patch(
                    "pretty_listener.community_install.verify_community_install",
                    return_value=report,
                ) as verify,
                mock.patch.object(sys, "stdout", stdout),
            ):
                exit_code = cli.main(
                    [
                        "--verify-community-diarization",
                        "--community-report",
                        str(report_path),
                    ]
                )

            saved_report = json.loads(report_path.read_text(encoding="utf-8"))

        self.assertEqual(0, exit_code)
        verify.assert_called_once_with()
        serialized = "".join(call.args[0] for call in stdout.write.call_args_list)
        self.assertEqual(report, json.loads(serialized))
        self.assertEqual(report, saved_report)

    def test_cli_community_verify_returns_failure_for_invalid_install(self) -> None:
        report = {"ready": False, "reasons": ["model file is missing"]}
        with tempfile.TemporaryDirectory() as temp_dir:
            report_path = Path(temp_dir) / "community.json"
            with (
                mock.patch(
                    "pretty_listener.community_install.verify_community_install",
                    return_value=report,
                ) as verify,
                mock.patch.object(sys, "stdout", None),
            ):
                exit_code = cli.main(
                    [
                        "--verify-community-diarization",
                        "--community-report",
                        str(report_path),
                    ]
                )

            saved_report = json.loads(report_path.read_text(encoding="utf-8"))

        self.assertEqual(1, exit_code)
        verify.assert_called_once_with()
        self.assertEqual(report, saved_report)
