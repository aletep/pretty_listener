from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pretty_listener import community_install
from pretty_listener.community_install import (
    CommunityInstallError,
    install_community_runtime,
    verify_community_install,
)


class CommunityInstallVerificationTest(unittest.TestCase):
    _MODEL_BYTES = b"pinned-community-model"
    _MODEL_FILE = "weights/model.bin"

    def _write_exact_install(self, root: Path) -> Path:
        runtime_python = root / "runtime" / "bin" / "python"
        runtime_python.parent.mkdir(parents=True)
        runtime_python.write_bytes(b"python")
        model_dir = root / "model"
        (model_dir / "config.yaml").parent.mkdir(parents=True)
        (model_dir / "config.yaml").write_text("pipeline: community\n")
        model_file = model_dir / self._MODEL_FILE
        model_file.parent.mkdir(parents=True)
        model_file.write_bytes(self._MODEL_BYTES)
        manifest = {
            "schema_version": 1,
            "runtime_version": community_install.COMMUNITY_RUNTIME_VERSION,
            "repo_id": community_install.COMMUNITY_REPO_ID,
            "model_revision": community_install.COMMUNITY_REVISION,
            "model_license": "CC-BY-4.0",
            "python": "3.10.12",
            "packages": {
                "pyannote.audio": community_install.PYANNOTE_AUDIO_VERSION,
                "torch": community_install.TORCH_VERSION,
                "torchaudio": community_install.TORCHAUDIO_VERSION,
                "torchcodec": community_install.TORCHCODEC_VERSION,
            },
            "files": {
                self._MODEL_FILE: {
                    "size": len(self._MODEL_BYTES),
                    "sha256": hashlib.sha256(self._MODEL_BYTES).hexdigest(),
                }
            },
        }
        (root / "install-manifest.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )
        return model_file

    def _verification_patches(self) -> tuple[mock._patch, mock._patch]:
        expected_files = {
            self._MODEL_FILE: (
                len(self._MODEL_BYTES),
                hashlib.sha256(self._MODEL_BYTES).hexdigest(),
            )
        }
        versions = {
            "python": "3.10.12",
            "pyannote.audio": community_install.PYANNOTE_AUDIO_VERSION,
            "torch": community_install.TORCH_VERSION,
            "torchaudio": community_install.TORCHAUDIO_VERSION,
            "torchcodec": community_install.TORCHCODEC_VERSION,
        }
        return (
            mock.patch.object(
                community_install, "EXPECTED_MODEL_FILES", expected_files
            ),
            mock.patch.object(
                community_install,
                "_runtime_package_versions",
                return_value=versions,
            ),
        )

    def test_missing_install_is_reported_without_starting_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "missing"
            with mock.patch.object(
                community_install, "_runtime_package_versions"
            ) as package_versions:
                report = verify_community_install(root)

        self.assertFalse(report["ready"])
        self.assertIn("install manifest is missing or invalid", report["reasons"])
        self.assertIn("isolated Python runtime is missing", report["reasons"])
        self.assertIn("Community-1 model config is missing", report["reasons"])
        package_versions.assert_not_called()

    def test_corrupt_manifest_is_rejected_without_starting_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "install"
            runtime_python = root / "runtime" / "bin" / "python"
            runtime_python.parent.mkdir(parents=True)
            runtime_python.write_bytes(b"python")
            model_dir = root / "model"
            model_dir.mkdir()
            (model_dir / "config.yaml").write_text("pipeline: community\n")
            (root / "install-manifest.json").write_text("{not-json")
            with mock.patch.object(
                community_install, "_runtime_package_versions"
            ) as package_versions:
                report = verify_community_install(root)

        self.assertFalse(report["ready"])
        self.assertEqual(
            ["install manifest is missing or invalid"], report["reasons"]
        )
        package_versions.assert_not_called()

    def test_exact_pinned_manifest_and_runtime_are_ready(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "install"
            self._write_exact_install(root)
            expected_patch, versions_patch = self._verification_patches()
            with expected_patch, versions_patch as package_versions:
                report = verify_community_install(root)

        self.assertTrue(report["ready"])
        self.assertEqual([], report["reasons"])
        self.assertEqual(
            community_install.COMMUNITY_REVISION, report["model_revision"]
        )
        package_versions.assert_called_once()

    def test_modified_pinned_weight_is_rejected_before_runtime_check(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "install"
            model_file = self._write_exact_install(root)
            model_file.write_bytes(b"tampered")
            expected_patch, versions_patch = self._verification_patches()
            with expected_patch, versions_patch as package_versions:
                report = verify_community_install(root)

        self.assertFalse(report["ready"])
        self.assertTrue(
            any("integrity verification" in reason for reason in report["reasons"])
        )
        package_versions.assert_not_called()


class CommunityInstallerFlowTest(unittest.TestCase):
    def test_intel_macos_is_rejected_before_install(self) -> None:
        with (
            mock.patch.object(community_install.sys, "platform", "darwin"),
            mock.patch.object(
                community_install.platform, "machine", return_value="x86_64"
            ),
        ):
            with self.assertRaisesRegex(CommunityInstallError, "Apple Silicon"):
                community_install._validate_supported_platform()

    def test_offline_check_uses_packaged_worker_resolver(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime_python = root / "python"
            worker = root / "community_worker.py"
            model = root / "model"
            runtime_python.write_bytes(b"python")
            worker.write_text("# worker\n", encoding="utf-8")
            model.mkdir()
            completed = mock.Mock(returncode=0, stdout="", stderr="")
            with (
                mock.patch.object(
                    community_install,
                    "community_worker_script",
                    return_value=worker,
                ),
                mock.patch.object(
                    community_install.subprocess,
                    "run",
                    return_value=completed,
                ) as run,
            ):
                community_install._verify_offline_pipeline_load(
                    runtime_python, model
                )

        self.assertEqual(str(worker), run.call_args.args[0][1])

    def test_hugging_face_auth_preflight_precedes_download_venv_and_pip(self) -> None:
        events: list[str] = []

        class FakeApi:
            def whoami(self, *, token: bool) -> dict[str, str]:
                self_test.assertTrue(token)
                events.append("auth")
                return {"name": "tester"}

        self_test = self
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "community"
            installer_python = Path(temp_dir) / "python"
            installer_python.write_bytes(b"python")

            def snapshot_download(**kwargs: object) -> None:
                events.append("download")
                self.assertEqual(community_install.COMMUNITY_REPO_ID, kwargs["repo_id"])
                self.assertEqual(
                    community_install.COMMUNITY_REVISION, kwargs["revision"]
                )
                self.assertTrue(kwargs["token"])

            def verify_weights(_model_dir: Path) -> None:
                events.append("weights")

            def run_command(command: list[str]) -> None:
                if command[1:3] == ["-m", "venv"]:
                    events.append("venv")
                    runtime_python = Path(command[3]) / "bin" / "python"
                    runtime_python.parent.mkdir(parents=True)
                    runtime_python.write_bytes(b"python")
                    return
                events.append("pip")

            def verify_offline(_runtime_python: Path, _model_dir: Path) -> None:
                events.append("offline")

            with (
                mock.patch.object(
                    community_install, "community_install_root", return_value=target
                ),
                mock.patch.object(
                    community_install,
                    "verify_community_install",
                    side_effect=[{"ready": False}, {"ready": True}],
                ),
                mock.patch("huggingface_hub.HfApi", FakeApi),
                mock.patch(
                    "huggingface_hub.snapshot_download", side_effect=snapshot_download
                ),
                mock.patch.object(
                    community_install,
                    "_verify_expected_model_files",
                    side_effect=verify_weights,
                ),
                mock.patch.object(
                    community_install,
                    "_installer_python",
                    return_value=installer_python,
                ),
                mock.patch.object(community_install, "_run", side_effect=run_command),
                mock.patch.object(
                    community_install,
                    "_runtime_package_versions",
                    return_value={
                        "python": "3.10.12",
                        "pyannote.audio": community_install.PYANNOTE_AUDIO_VERSION,
                        "torch": community_install.TORCH_VERSION,
                        "torchaudio": community_install.TORCHAUDIO_VERSION,
                        "torchcodec": community_install.TORCHCODEC_VERSION,
                    },
                ),
                mock.patch.object(
                    community_install,
                    "_verify_offline_pipeline_load",
                    side_effect=verify_offline,
                ),
                mock.patch.object(community_install, "_hash_tree", return_value={}),
            ):
                report = install_community_runtime()

        self.assertTrue(report["ready"])
        self.assertEqual(
            ["auth", "download", "weights", "venv", "pip", "pip", "offline"],
            events,
        )

    def test_auth_failure_cleans_staging_before_venv_and_redacts_token(self) -> None:
        secret = "hf_secret_token_that_must_not_leak"

        class FailingApi:
            def whoami(self, *, token: bool) -> None:
                del token
                raise RuntimeError(f"unauthorized token={secret}")

        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "community"
            with (
                mock.patch.object(
                    community_install, "community_install_root", return_value=target
                ),
                mock.patch.object(
                    community_install,
                    "verify_community_install",
                    return_value={"ready": False},
                ),
                mock.patch("huggingface_hub.HfApi", FailingApi),
                mock.patch.object(
                    community_install, "_installer_python"
                ) as installer_python,
                mock.patch.object(community_install, "_run") as run_command,
                mock.patch.object(
                    community_install, "_verify_offline_pipeline_load"
                ) as verify_offline,
            ):
                with self.assertRaises(CommunityInstallError) as raised:
                    install_community_runtime()

            staging = list(target.parent.glob(f".{target.name}.staging-*"))

        installer_python.assert_not_called()
        run_command.assert_not_called()
        verify_offline.assert_not_called()
        self.assertEqual([], staging)
        self.assertNotIn(secret, str(raised.exception))
        self.assertIn("hf auth login", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
