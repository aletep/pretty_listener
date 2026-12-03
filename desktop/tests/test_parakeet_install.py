from __future__ import annotations

import hashlib
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import tempfile
import threading
import unittest
from unittest import mock

from pretty_listener import cli, model_download, parakeet_install, settings
from pretty_listener.model_download import (
    DownloadCancelled,
    ModelDownloadProgress,
    ModelDownloadRequest,
    ModelDownloadResult,
)
from pretty_listener.parakeet_install import (
    ParakeetInstallError,
    ParakeetRuntimeUnavailable,
    install_parakeet_runtime,
    resolve_parakeet_runtime,
    verify_parakeet_install,
)


class ParakeetInstallTest(unittest.TestCase):
    MODEL_BYTES = b"pinned-parakeet-model"

    def _model_patches(self, payload: bytes | None = None) -> tuple[mock._patch, mock._patch]:
        payload = self.MODEL_BYTES if payload is None else payload
        return (
            mock.patch.object(
                parakeet_install, "PARAKEET_MODEL_SIZE", len(payload)
            ),
            mock.patch.object(
                parakeet_install,
                "PARAKEET_MODEL_SHA256",
                hashlib.sha256(payload).hexdigest(),
            ),
        )

    @staticmethod
    def _stage_runtime(staging: Path, **_kwargs: object):
        runtime_root = staging / "runtime"
        executable = runtime_root / "bin" / "nemo-speech"
        executable.parent.mkdir(parents=True)
        executable.write_bytes(b"runtime")
        return "managed", runtime_root, parakeet_install._hash_tree(runtime_root)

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
        self.assertEqual(parakeet_install.PARAKEET_MODEL_SIZE, request.expected_size_bytes)
        self.assertIsNone(request.token)

    def test_download_request_uses_settings_and_endpoint_overrides(self) -> None:
        with (
            mock.patch.object(
                settings,
                "load_model_download_settings",
                return_value=settings.ModelDownloadSettings("proxy", "stable"),
            ),
            mock.patch.dict(
                os.environ,
                {"PRETTY_LISTENER_HF_ENDPOINT": "https://mirror.example/"},
                clear=True,
            ),
        ):
            request = parakeet_install.parakeet_model_download_request(Path("/models"))
            self.assertEqual("proxy", request.route_policy)
            self.assertEqual("stable", request.profile)
            self.assertEqual("https://mirror.example", request.endpoint)
            with mock.patch.dict(
                os.environ,
                {
                    "PRETTY_LISTENER_HF_DOWNLOAD_MODE": "direct",
                    "HF_ENDPOINT": "https://preferred.example/",
                },
            ):
                overridden = parakeet_install.parakeet_model_download_request(Path("/models"))
            self.assertEqual("direct", overridden.route_policy)
            self.assertEqual("https://preferred.example", overridden.endpoint)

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
                    parakeet_install, "_download_parakeet_model"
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

    def test_installer_allows_verified_xet_download_to_persistent_cache(self) -> None:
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
                self.assertFalse(kwargs.get("force_http", False))
                self.assertEqual(target.parent / ".downloads" / target.name, destination.parent)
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
                    "_download_parakeet_model",
                    side_effect=download,
                ) as downloader,
            ):
                runtime = install_parakeet_runtime()
                installed_model = runtime.model_path.read_bytes()

        downloader.assert_called_once()
        self.assertEqual(self.MODEL_BYTES, installed_model)

    def test_cancelled_http_install_resumes_completed_blocks_and_keeps_hub_cache(self) -> None:
        payload = bytes(range(251)) * 8_000
        chunk_size = 128 * 1024
        requested_ranges: list[tuple[int, int]] = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                match = re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers.get("Range", ""))
                if match is None:
                    self.send_error(400)
                    return
                start, end = map(int, match.groups())
                end = min(end, len(payload) - 1)
                requested_ranges.append((start, end))
                body = payload[start : end + 1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("ETag", hashlib.sha256(payload).hexdigest())
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args: object) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        original_http = model_download.resumable_http_download

        def small_blocks(**kwargs: object):
            return original_http(**kwargs, chunk_size=chunk_size)

        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                target = Path(temp_dir) / "managed-version"
                cache = target.parent / ".downloads" / target.name
                partial = cache / (parakeet_install.PARAKEET_MODEL_FILENAME + ".part")
                metadata = partial.with_suffix(partial.suffix + ".json")
                hub_metadata = cache / ".cache" / "huggingface" / "download" / "cached.metadata"
                cancel = threading.Event()

                def interrupted_xet(*_args: object, **_kwargs: object):
                    hub_metadata.parent.mkdir(parents=True, exist_ok=True)
                    hub_metadata.write_bytes(b"retained Hub metadata")
                    raise RuntimeError("use the local HTTP fixture")

                def cancel_after_completed_block(_event: object) -> None:
                    if metadata.exists() and json.loads(metadata.read_text())["completed"]:
                        cancel.set()

                size_patch, sha_patch = self._model_patches(payload)
                with (
                    size_patch,
                    sha_patch,
                    mock.patch.object(parakeet_install, "parakeet_install_root", return_value=target),
                    mock.patch.object(parakeet_install, "_stage_runtime", side_effect=self._stage_runtime),
                    mock.patch.object(parakeet_install, "_verify_runtime_version"),
                    # Keep this filesystem/HTTP regression in-process so the
                    # small range size and failure injection reach the worker.
                    # Process-service cancellation is checked separately below.
                    mock.patch.object(parakeet_install, "_download_parakeet_model", side_effect=model_download.download_model_request),
                    mock.patch.object(model_download, "_download_with_huggingface_xet", side_effect=interrupted_xet) as xet,
                    mock.patch.object(model_download, "resumable_http_download", side_effect=small_blocks),
                    mock.patch.dict(model_download.PROFILE_CONCURRENCY, {"maximum": 1}),
                    mock.patch.object(settings, "load_model_download_settings", return_value=settings.ModelDownloadSettings("direct", "maximum")),
                    mock.patch.dict(os.environ, {"HF_ENDPOINT": f"http://127.0.0.1:{server.server_port}"}),
                ):
                    with self.assertRaises(DownloadCancelled):
                        install_parakeet_runtime(progress=cancel_after_completed_block, cancel_event=cancel)
                    self.assertFalse(target.exists())
                    self.assertTrue(partial.is_file())
                    self.assertEqual(b"retained Hub metadata", hub_metadata.read_bytes())
                    self.assertEqual([], list(target.parent.glob(f".{target.name}.staging-*")))
                    self.assertFalse((target.parent / f".{target.name}.install-lock").exists())
                    completed = set(json.loads(metadata.read_text())["completed"])
                    self.assertTrue(completed)
                    first_request_count = len(requested_ranges)

                    runtime = install_parakeet_runtime()

                    xet.assert_called_once()
                    repeated_ranges = requested_ranges[first_request_count:]
                    fetched_starts = {start for start, end in repeated_ranges if end > start}
                    self.assertTrue({index * chunk_size for index in completed}.isdisjoint(fetched_starts))
                    self.assertEqual(payload, runtime.model_path.read_bytes())
                    self.assertEqual(b"retained Hub metadata", hub_metadata.read_bytes())
                    self.assertTrue(verify_parakeet_install(target)["ready"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_xet_cancellation_closes_process_service_before_install_can_publish(self) -> None:
        cancel = threading.Event()
        service = mock.Mock()
        service.busy = True
        event = ModelDownloadProgress(
            job_id="test",
            model_kind="parakeet",
            stage="downloading",
            downloaded_bytes=0,
            total_bytes=parakeet_install.PARAKEET_MODEL_SIZE,
            engine="xet",
        )
        service.poll_events.return_value = [event]
        request = parakeet_install.parakeet_model_download_request(Path("/models"))

        with mock.patch.object(parakeet_install, "ModelDownloadService", return_value=service):
            with self.assertRaises(DownloadCancelled):
                parakeet_install._download_parakeet_model(
                    request,
                    progress=lambda _event: cancel.set(),
                    cancel_event=cancel,
                )

        service.start.assert_called_once_with(request)
        service.poll_events.assert_called_once()
        # close() cooperatively cancels, then terminates an unresponsive Xet
        # process; neither that worker nor its install lock is left running.
        service.close.assert_called_once()

    def test_cancellation_terminates_real_worker_blocked_in_hub_request(self) -> None:
        hub_entered = threading.Event()
        release_hub = threading.Event()
        cancel = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def do_HEAD(self) -> None:
                hub_entered.set()
                release_hub.wait(10)
                self.send_response(503)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *_args: object) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()

        def cancel_blocked_request() -> None:
            hub_entered.wait(5)
            cancel.set()

        canceller = threading.Thread(target=cancel_blocked_request, daemon=True)
        canceller.start()
        service = model_download.ModelDownloadService()
        original_start = service.start
        workers = []

        def track_worker(request) -> None:
            original_start(request)
            workers.append(service._process)

        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                request = ModelDownloadRequest(
                    job_id="blocked-hub",
                    model_kind="parakeet",
                    repo_id="test/parakeet",
                    destination=temp_dir,
                    filenames=("model.gguf",),
                    endpoint=f"http://127.0.0.1:{server.server_port}",
                    route_policy="direct",
                )
                with (
                    mock.patch.object(parakeet_install, "ModelDownloadService", return_value=service),
                    mock.patch.object(service, "start", side_effect=track_worker),
                ):
                    with self.assertRaises(DownloadCancelled):
                        parakeet_install._download_parakeet_model(
                            request, progress=None, cancel_event=cancel
                        )
                self.assertTrue(hub_entered.is_set())
                self.assertFalse(service.busy)
                self.assertEqual(1, len(workers))
                self.assertFalse(workers[0].is_alive())
        finally:
            release_hub.set()
            cancel.set()
            service.close()
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=2)
            canceller.join(timeout=2)

    def test_invalid_download_is_never_published_and_staging_is_removed(self) -> None:
        size_patch, sha_patch = self._model_patches()
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "managed"

            def bad_download(request, **_kwargs: object):
                path = Path(request.destination) / request.filenames[0]
                path.write_bytes(b"x" * len(self.MODEL_BYTES))
                return ModelDownloadResult("job", str(path), "direct", "xet", False)

            with (
                size_patch,
                sha_patch,
                mock.patch.object(parakeet_install, "parakeet_install_root", return_value=target),
                mock.patch.object(parakeet_install, "_stage_runtime", side_effect=self._stage_runtime),
                mock.patch.object(parakeet_install, "_download_parakeet_model", side_effect=bad_download),
            ):
                with self.assertRaisesRegex(ParakeetInstallError, "SHA-256"):
                    install_parakeet_runtime()

            self.assertFalse(target.exists())
            self.assertEqual([], list(target.parent.glob(f".{target.name}.staging-*")))
            self.assertFalse((target.parent / f".{target.name}.install-lock").exists())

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
