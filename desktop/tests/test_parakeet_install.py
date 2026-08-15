from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from pretty_listener import cli, parakeet_install
from pretty_listener.model_download import ModelDownloadResult
from pretty_listener.parakeet_install import (
    ParakeetInstallError,
    ParakeetRuntimeUnavailable,
    install_parakeet_runtime,
    resolve_parakeet_runtime,
    verify_parakeet_install,
)


class ParakeetInstallTest(unittest.TestCase):
    MODEL_BYTES = b"pinned-parakeet-model"

    def _model_patches(self) -> tuple[mock._patch, mock._patch]:
        return (
            mock.patch.object(
                parakeet_install, "PARAKEET_MODEL_SIZE", len(self.MODEL_BYTES)
            ),
            mock.patch.object(
                parakeet_install,
                "PARAKEET_MODEL_SHA256",
                hashlib.sha256(self.MODEL_BYTES).hexdigest(),
            ),
        )

    def _write_install(self, root: Path) -> tuple[Path, Path]:
        model_path = root / parakeet_install.PARAKEET_MODEL_FILENAME
        model_path.parent.mkdir(parents=True)
        model_path.write_bytes(self.MODEL_BYTES)
        executable = root / "runtime" / "bin" / "nemo-speech"
        executable.parent.mkdir(parents=True)
        executable.write_bytes(b"runtime")
        runtime_files = parakeet_install._hash_tree(root / "runtime")
        manifest = {
            "schema_version": parakeet_install.INSTALL_MANIFEST_SCHEMA,
            "target": parakeet_install._platform_target(),
            "model": {
                "id": parakeet_install.PARAKEET_MODEL_ID,
                "backend": parakeet_install.PARAKEET_BACKEND,
                "repo_id": parakeet_install.PARAKEET_REPO_ID,
                "revision": parakeet_install.PARAKEET_REVISION,
                "filename": parakeet_install.PARAKEET_MODEL_FILENAME,
                "size": len(self.MODEL_BYTES),
                "sha256": hashlib.sha256(self.MODEL_BYTES).hexdigest(),
                "license": parakeet_install.PARAKEET_MODEL_LICENSE,
            },
            "runtime": {
                "mode": "managed",
                "version": parakeet_install.NEMO_SPEECH_RUNTIME_VERSION,
                "source_url": parakeet_install.NEMO_SPEECH_SOURCE_URL,
                "source_revision": parakeet_install.NEMO_SPEECH_SOURCE_REVISION,
                "backend": parakeet_install.PARAKEET_BACKEND,
                "device": parakeet_install.NEMO_SPEECH_DEVICE,
                "files": runtime_files,
            },
        }
        (root / "install-manifest.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )
        return model_path, executable

    def test_download_request_is_exact_and_public(self) -> None:
        request = parakeet_install.parakeet_model_download_request(Path("/models"))

        self.assertEqual(parakeet_install.PARAKEET_REPO_ID, request.repo_id)
        self.assertEqual(parakeet_install.PARAKEET_REVISION, request.revision)
        self.assertEqual((parakeet_install.PARAKEET_MODEL_FILENAME,), request.filenames)
        self.assertEqual(parakeet_install.PARAKEET_MODEL_SHA256, request.expected_sha256)
        self.assertIsNone(request.token)

    def test_missing_manifest_fails_closed_without_executing_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with mock.patch.object(
                parakeet_install, "_verify_runtime_version"
            ) as runtime_version:
                report = verify_parakeet_install(root)

        self.assertFalse(report["ready"])
        self.assertEqual(
            ["install manifest is missing or invalid"], report["reasons"]
        )
        runtime_version.assert_not_called()

    def test_exact_managed_install_is_ready_and_tampering_is_rejected(self) -> None:
        model_size_patch, model_sha_patch = self._model_patches()
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "install"
            model_path, executable = self._write_install(root)
            with (
                model_size_patch,
                model_sha_patch,
                mock.patch.object(parakeet_install, "_verify_runtime_version"),
            ):
                ready = verify_parakeet_install(root)
                executable.write_bytes(b"tampered")
                tampered = verify_parakeet_install(root)

        self.assertTrue(ready["ready"])
        self.assertEqual(str(model_path), ready["model_path"])
        self.assertFalse(tampered["ready"])
        self.assertTrue(
            any("integrity verification" in reason for reason in tampered["reasons"])
        )

    def test_external_override_requires_both_paths_and_checks_model(self) -> None:
        with mock.patch.dict(
            os.environ,
            {"PRETTY_LISTENER_PARAKEET_BINARY": "/tmp/nemo-speech"},
            clear=True,
        ):
            with self.assertRaisesRegex(ParakeetRuntimeUnavailable, "together"):
                resolve_parakeet_runtime()

        model_size_patch, model_sha_patch = self._model_patches()
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            executable = root / "runtime" / "bin" / "nemo-speech"
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"runtime")
            model = root / "model.gguf"
            model.write_bytes(self.MODEL_BYTES)
            environment = {
                "PRETTY_LISTENER_PARAKEET_BINARY": str(executable),
                "PRETTY_LISTENER_PARAKEET_MODEL_PATH": str(model),
            }
            with (
                model_size_patch,
                model_sha_patch,
                mock.patch.dict(os.environ, environment, clear=True),
                mock.patch.object(parakeet_install, "_verify_adoptable_runtime"),
            ):
                runtime = resolve_parakeet_runtime()

        self.assertEqual(executable, runtime.executable)
        self.assertEqual(model, runtime.model_path)
        self.assertEqual(
            parakeet_install.NEMO_SPEECH_SOURCE_REVISION,
            runtime.runtime_source_revision,
        )

    def test_packaged_build_rejects_environment_runtime_override(self) -> None:
        environment = {
            "PRETTY_LISTENER_PARAKEET_BINARY": "/tmp/runtime/bin/nemo-speech",
            "PRETTY_LISTENER_PARAKEET_MODEL_PATH": "/tmp/model.gguf",
        }
        with (
            mock.patch.dict(os.environ, environment, clear=True),
            mock.patch.object(parakeet_install, "is_frozen", return_value=True),
        ):
            with self.assertRaisesRegex(ParakeetRuntimeUnavailable, "disabled"):
                resolve_parakeet_runtime()

    def test_installer_reuses_verified_model_and_publishes_atomically(self) -> None:
        model_size_patch, model_sha_patch = self._model_patches()
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "managed"
            target.mkdir()
            existing_model = target / parakeet_install.PARAKEET_MODEL_FILENAME
            existing_model.write_bytes(self.MODEL_BYTES)

            def stage_runtime(
                staging: Path,
                **_kwargs: object,
            ) -> tuple[str, Path, dict[str, dict[str, object]]]:
                runtime_root = staging / "runtime"
                executable = runtime_root / "bin" / "nemo-speech"
                executable.parent.mkdir(parents=True)
                executable.write_bytes(b"runtime")
                return "managed", runtime_root, parakeet_install._hash_tree(runtime_root)

            with (
                model_size_patch,
                model_sha_patch,
                mock.patch.object(
                    parakeet_install, "parakeet_install_root", return_value=target
                ),
                mock.patch.object(
                    parakeet_install, "_stage_runtime", side_effect=stage_runtime
                ),
                mock.patch.object(parakeet_install, "_verify_runtime_version"),
                mock.patch.object(
                    parakeet_install, "download_model_request"
                ) as download,
            ):
                runtime = install_parakeet_runtime()
                report = verify_parakeet_install(target)
                installed_model = runtime.model_path.read_bytes()
                backup_exists = bool(
                    list(target.parent.glob(f"{target.name}.invalid-*"))
                )

        download.assert_not_called()
        self.assertTrue(report["ready"])
        self.assertEqual(target / "runtime" / "bin" / "nemo-speech", runtime.executable)
        self.assertEqual(self.MODEL_BYTES, installed_model)
        self.assertTrue(backup_exists)

    def test_installer_forces_hash_verifying_http_download(self) -> None:
        model_size_patch, model_sha_patch = self._model_patches()
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "managed"

            def stage_runtime(
                staging: Path,
                **_kwargs: object,
            ) -> tuple[str, Path, dict[str, dict[str, object]]]:
                runtime_root = staging / "runtime"
                executable = runtime_root / "bin" / "nemo-speech"
                executable.parent.mkdir(parents=True)
                executable.write_bytes(b"runtime")
                return "managed", runtime_root, parakeet_install._hash_tree(runtime_root)

            def download(request: object, **kwargs: object) -> ModelDownloadResult:
                destination = Path(request.destination) / request.filenames[0]
                destination.write_bytes(self.MODEL_BYTES)
                self.assertTrue(kwargs["force_http"])
                return ModelDownloadResult("job", str(destination), "direct", "http", False)

            with (
                model_size_patch,
                model_sha_patch,
                mock.patch.object(
                    parakeet_install, "parakeet_install_root", return_value=target
                ),
                mock.patch.object(
                    parakeet_install, "_stage_runtime", side_effect=stage_runtime
                ),
                mock.patch.object(parakeet_install, "_verify_runtime_version"),
                mock.patch.object(
                    parakeet_install,
                    "download_model_request",
                    side_effect=download,
                ) as downloader,
            ):
                runtime = install_parakeet_runtime()
                installed_model = runtime.model_path.read_bytes()

        downloader.assert_called_once()
        self.assertEqual(self.MODEL_BYTES, installed_model)

    def test_frozen_install_without_registered_bundle_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            staging = Path(temp_dir)
            with (
                mock.patch.object(parakeet_install, "is_frozen", return_value=True),
                mock.patch.object(
                    parakeet_install,
                    "_bundled_runtime_root",
                    return_value=staging / "missing",
                ),
            ):
                with self.assertRaisesRegex(ParakeetInstallError, "no verified"):
                    parakeet_install._stage_runtime(
                        staging,
                        runtime_prefix=None,
                        source_checkout=None,
                    )

    def test_runtime_version_matches_the_real_lowercase_cli_contract(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            executable = Path(temp_dir) / "nemo-speech"
            executable.write_bytes(b"binary")
            valid = mock.Mock(
                returncode=0,
                stdout="nemo-speech 1.0.0\n",
                stderr="",
            )
            with mock.patch.object(
                parakeet_install.subprocess, "run", return_value=valid
            ):
                parakeet_install._verify_runtime_version(executable)

            invalid = mock.Mock(
                returncode=0,
                stdout="NeMo-Speech.cpp 1.0.0\n",
                stderr="",
            )
            with mock.patch.object(
                parakeet_install.subprocess, "run", return_value=invalid
            ):
                with self.assertRaisesRegex(ParakeetInstallError, "version"):
                    parakeet_install._verify_runtime_version(executable)

    def test_adopted_prefix_copies_only_the_complete_pinned_runtime_closure(self) -> None:
        payloads = {
            "bin/nemo-speech": b"cli",
            "lib/runtime.so": b"library",
        }
        expected = {
            relative: (len(payload), hashlib.sha256(payload).hexdigest())
            for relative, payload in payloads.items()
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "source"
            destination = root / "destination"
            for relative, payload in payloads.items():
                path = source / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(payload)
            malicious = source / "lib" / "libggml.so.0"
            malicious.write_bytes(b"unreviewed")
            with (
                mock.patch.object(
                    parakeet_install,
                    "PINNED_ADOPTABLE_RUNTIME_FILES",
                    {"test-target": expected},
                ),
                mock.patch.object(
                    parakeet_install, "_platform_target", return_value="test-target"
                ),
                mock.patch.object(parakeet_install, "_verify_runtime_version"),
            ):
                parakeet_install._copy_adoptable_runtime(source, destination)
            malicious_was_copied = (destination / "lib" / "libggml.so.0").exists()
            copied_library = (destination / "lib" / "runtime.so").read_bytes()

        self.assertFalse(malicious_was_copied)
        self.assertEqual(b"library", copied_library)

    def test_install_lock_honours_cancellation_and_keeps_owner_lock(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "install"
            first = parakeet_install._acquire_install_lock(
                target,
                progress=None,
                cancel_event=None,
            )
            cancelled = threading.Event()
            cancelled.set()
            try:
                with self.assertRaisesRegex(Exception, "cancelled"):
                    parakeet_install._acquire_install_lock(
                        target,
                        progress=None,
                        cancel_event=cancelled,
                    )
                self.assertTrue(first[0].is_dir())
            finally:
                parakeet_install._release_install_lock(first)

    def test_integrity_hash_cache_uses_file_identity_and_invalidates_on_change(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "artifact"
            path.write_bytes(b"first")
            first_hash = hashlib.sha256(b"first").hexdigest()
            original_sha = parakeet_install._sha256
            parakeet_install._clear_integrity_cache()
            with mock.patch.object(
                parakeet_install, "_sha256", wraps=original_sha
            ) as sha256:
                self.assertEqual(
                    first_hash,
                    parakeet_install._verified_sha256(path, first_hash),
                )
                self.assertEqual(
                    first_hash,
                    parakeet_install._verified_sha256(path, first_hash),
                )
                self.assertEqual(1, sha256.call_count)
                path.write_bytes(b"second")
                second_hash = hashlib.sha256(b"second").hexdigest()
                self.assertEqual(
                    second_hash,
                    parakeet_install._verified_sha256(path, second_hash),
                )
                self.assertEqual(2, sha256.call_count)

    def test_cli_verify_writes_report_when_windowed_stdout_is_missing(self) -> None:
        report = {"ready": True, "model_revision": "pinned", "reasons": []}
        with tempfile.TemporaryDirectory() as temp_dir:
            report_path = Path(temp_dir) / "parakeet.json"
            with (
                mock.patch.object(
                    parakeet_install,
                    "verify_parakeet_install",
                    return_value=report,
                ) as verify,
                mock.patch.object(parakeet_install.sys, "stdout", None),
            ):
                exit_code = cli.main(
                    [
                        "--verify-parakeet",
                        "--parakeet-report",
                        str(report_path),
                    ]
                )
            saved = json.loads(report_path.read_text(encoding="utf-8"))

        self.assertEqual(0, exit_code)
        self.assertEqual(report, saved)
        verify.assert_called_once_with()

    def test_cli_install_forwards_release_runtime_prefix(self) -> None:
        report = {"ready": True, "reasons": []}
        with tempfile.TemporaryDirectory() as temp_dir:
            runtime_prefix = Path(temp_dir) / "runtime"
            report_path = Path(temp_dir) / "report.json"
            with (
                mock.patch.object(
                    parakeet_install, "install_parakeet_runtime"
                ) as install,
                mock.patch.object(
                    parakeet_install,
                    "verify_parakeet_install",
                    return_value=report,
                ),
                mock.patch.object(parakeet_install.sys, "stdout", None),
            ):
                exit_code = cli.main(
                    [
                        "--install-parakeet",
                        "--parakeet-runtime-prefix",
                        str(runtime_prefix),
                        "--parakeet-report",
                        str(report_path),
                    ]
                )

        self.assertEqual(0, exit_code)
        install.assert_called_once_with(
            runtime_prefix=runtime_prefix,
            source_checkout=None,
        )


if __name__ == "__main__":
    unittest.main()
