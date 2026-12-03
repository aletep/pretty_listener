from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import time
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from pretty_listener.model_download import (
    DIRECTORY_INTEGRITY_FILE,
    DownloadCancelled,
    ModelDownloadService,
    ModelDownloadRequest,
    RemoteFileInfo,
    RouteProbeResult,
    _download_with_huggingface_xet,
    _huggingface_environment,
    _partial_state_matches,
    _redact_url_credentials,
    _resolve_dynamic_request,
    configure_huggingface_environment,
    download_model_request,
    model_directory_is_valid,
    resumable_http_download,
    select_network_route,
)


class RangeServer:
    def __init__(
        self, payload: bytes, fail_range_requests: int = 0, *,
        redirect_url: str | None = None, linked_etag: bool = True,
    ) -> None:
        self.payload = payload
        self.etag = hashlib.sha256(payload).hexdigest()
        self.ranges: list[tuple[int, int]] = []
        self.requests: list[tuple[str, str | None]] = []
        self.fail_range_requests = fail_range_requests
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                owner.requests.append((self.path, self.headers.get("Authorization")))
                if redirect_url:
                    self.send_response(302)
                    self.send_header("Location", redirect_url)
                    self.send_header("X-Linked-Etag", owner.etag)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                raw_range = self.headers.get("Range") or ""
                match = re.fullmatch(r"bytes=(\d+)-(\d+)", raw_range)
                if match is None:
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(owner.payload)))
                    self.send_header("ETag", owner.etag)
                    self.end_headers()
                    self.wfile.write(owner.payload)
                    return
                start, end = (int(match.group(1)), int(match.group(2)))
                end = min(end, len(owner.payload) - 1)
                owner.ranges.append((start, end))
                if owner.fail_range_requests > 0 and end > start:
                    owner.fail_range_requests -= 1
                    self.send_response(503)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                data = owner.payload[start : end + 1]
                self.send_response(206)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(owner.payload)}")
                self.send_header("ETag", owner.etag)
                if linked_etag:
                    self.send_header("X-Linked-Etag", owner.etag)
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format: str, *args: object) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        host, port = self.server.server_address
        return f"http://{host}:{port}/model.bin"

    def __enter__(self) -> "RangeServer":
        self.thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


class ModelDownloadTest(unittest.TestCase):
    def test_auto_route_chooses_faster_route(self) -> None:
        def probe(route: str, url: str, token: str | None) -> RouteProbeResult:
            speeds = {"proxy": (1_000_000, 2.0), "direct": (1_000_000, 1.0)}
            downloaded, elapsed = speeds[route]
            return RouteProbeResult(route, downloaded, elapsed)

        with mock.patch.dict(
            "os.environ",
            {"HTTPS_PROXY": "http://127.0.0.1:1234"},
            clear=True,
        ):
            route, results = select_network_route(
                "https://example.test/model",
                "auto",
                probe=probe,
            )

        self.assertEqual("direct", route)
        self.assertEqual(2, len(results))

    def test_auto_route_prefers_proxy_when_difference_is_small(self) -> None:
        def probe(route: str, url: str, token: str | None) -> RouteProbeResult:
            elapsed = 1.0 if route == "proxy" else 0.95
            return RouteProbeResult(route, 1_000_000, elapsed)

        with mock.patch.dict(
            "os.environ",
            {"HTTPS_PROXY": "http://127.0.0.1:1234"},
            clear=True,
        ):
            route, _ = select_network_route(
                "https://example.test/model",
                "auto",
                probe=probe,
            )

        self.assertEqual("proxy", route)

    def test_proxy_credentials_are_redacted_from_diagnostics(self) -> None:
        message = "failed socks5://alice:secret@127.0.0.1:1080/path"

        redacted = _redact_url_credentials(message)

        self.assertNotIn("alice", redacted)
        self.assertNotIn("secret", redacted)
        self.assertIn("socks5://***@127.0.0.1", redacted)

    def test_parallel_download_assembles_and_verifies_file(self) -> None:
        payload = bytes(range(256)) * 4096
        with tempfile.TemporaryDirectory() as temp_dir, RangeServer(payload) as server:
            destination = Path(temp_dir) / "model.bin"

            resumed, sha256 = resumable_http_download(
                server.url,
                destination,
                route="direct",
                profile="maximum",
                chunk_size=128 * 1024,
            )

            self.assertFalse(resumed)
            self.assertEqual(server.etag, sha256)
            self.assertEqual(payload, destination.read_bytes())
            self.assertGreater(len(server.ranges), 2)
            self.assertFalse(destination.with_name("model.bin.part").exists())
            self.assertFalse(destination.with_name("model.bin.part.json").exists())

    def test_hub_redirect_hash_is_used_and_cdn_url_reused_without_bearer(self) -> None:
        payload = b"valid-model-content" * 20000
        with tempfile.TemporaryDirectory() as temp_dir, RangeServer(
            payload, linked_etag=False
        ) as cdn:
            cdn.etag = "a" * 64  # Xet's opaque CDN validator is not the content hash.
            with RangeServer(payload, redirect_url=cdn.url) as hub:
                destination = Path(temp_dir) / "model.bin"
                resumed, digest = resumable_http_download(
                    hub.url, destination, token="test-hub-token", chunk_size=64 * 1024
                )

                self.assertFalse(resumed)
                self.assertEqual(hashlib.sha256(payload).hexdigest(), digest)
                self.assertEqual(payload, destination.read_bytes())
                self.assertEqual(1, len(hub.requests))
                self.assertEqual("Bearer test-hub-token", hub.requests[0][1])
                self.assertTrue(all(auth is None for _, auth in cdn.requests))

    def test_hex_cdn_etag_alone_is_not_treated_as_sha256(self) -> None:
        payload = b"a model"
        with tempfile.TemporaryDirectory() as temp_dir, RangeServer(payload, linked_etag=False) as server:
            server.etag = "b" * 64
            destination = Path(temp_dir) / "model.bin"
            _, digest = resumable_http_download(server.url, destination)
            self.assertIsNone(digest)
            self.assertEqual(payload, destination.read_bytes())

    def test_intact_legacy_file_is_verified_without_transferring_it_again(self) -> None:
        payload = b"valid legacy weights" * 10000
        with tempfile.TemporaryDirectory() as temp_dir, RangeServer(payload) as server:
            destination = Path(temp_dir) / "model.bin"
            destination.write_bytes(payload)
            _, digest = resumable_http_download(server.url, destination)
            self.assertEqual(hashlib.sha256(payload).hexdigest(), digest)
            self.assertEqual([(0, 0)], server.ranges)

    def test_cancel_preserves_partial_and_next_run_resumes(self) -> None:
        payload = bytes(range(251)) * 6000
        with tempfile.TemporaryDirectory() as temp_dir, RangeServer(payload) as server:
            destination = Path(temp_dir) / "model.bin"
            cancel = threading.Event()

            def progress(
                downloaded: int,
                total: int,
                speed: float | None,
                eta: float | None,
                retries: int,
                resumed_bytes: int,
            ) -> None:
                if downloaded >= 256 * 1024:
                    cancel.set()

            with self.assertRaises(DownloadCancelled):
                resumable_http_download(
                    server.url,
                    destination,
                    route="direct",
                    profile="stable",
                    progress=progress,
                    cancel_event=cancel,
                    chunk_size=128 * 1024,
                )

            partial = destination.with_name("model.bin.part")
            sidecar = destination.with_name("model.bin.part.json")
            self.assertTrue(partial.exists())
            self.assertTrue(sidecar.exists())
            completed_before = set(json.loads(sidecar.read_text())["completed"])
            self.assertTrue(completed_before)
            ranges_before = list(server.ranges)

            resumed, _ = resumable_http_download(
                server.url,
                destination,
                route="direct",
                profile="maximum",
                chunk_size=128 * 1024,
            )

            self.assertTrue(resumed)
            self.assertEqual(payload, destination.read_bytes())
            completed_starts = {index * 128 * 1024 for index in completed_before}
            second_run_ranges = server.ranges[len(ranges_before) :]
            downloaded_starts = {start for start, _ in second_run_ranges if start != 0}
            self.assertTrue(completed_starts.isdisjoint(downloaded_starts))

    def test_partial_state_rejects_changed_etag(self) -> None:
        state = {
            "version": 1,
            "total_size": 100,
            "etag": "old",
            "chunk_size": 10,
            "completed": [0],
        }
        info = RemoteFileInfo(100, "new", None, "https://example.test/model")

        self.assertFalse(_partial_state_matches(state, info, 10))

    def test_confirmed_hash_corruption_removes_incompatible_partial(self) -> None:
        payload = b"valid-payload" * 4096
        with tempfile.TemporaryDirectory() as temp_dir, RangeServer(payload) as server:
            destination = Path(temp_dir) / "model.bin"

            with self.assertRaisesRegex(RuntimeError, "SHA-256"):
                resumable_http_download(
                    server.url,
                    destination,
                    route="direct",
                    expected_sha256="0" * 64,
                    chunk_size=128 * 1024,
                )

            self.assertFalse(destination.exists())
            self.assertFalse(destination.with_name("model.bin.part").exists())
            self.assertFalse(destination.with_name("model.bin.part.json").exists())

    def test_truncated_managed_final_is_resumed_and_verified(self) -> None:
        chunk_size = 128 * 1024
        payload = bytes(range(251)) * 5000
        completed_prefix = payload[: chunk_size * 2]

        def download_with_small_chunks(*args, **kwargs):  # type: ignore[no-untyped-def]
            kwargs["chunk_size"] = chunk_size
            return resumable_http_download(*args, **kwargs)

        with tempfile.TemporaryDirectory() as temp_dir, RangeServer(payload) as server:
            destination = Path(temp_dir) / "model.bin"
            destination.write_bytes(completed_prefix)
            request_value = ModelDownloadRequest(
                job_id="managed",
                model_kind="summary:test",
                repo_id="owner/repo",
                destination=temp_dir,
                filenames=(destination.name,),
                route_policy="direct",
                expected_size_bytes=len(payload),
                expected_sha256=server.etag,
            )

            with (
                mock.patch(
                    "pretty_listener.model_download.huggingface_resolve_url",
                    return_value=server.url,
                ),
                mock.patch(
                    "pretty_listener.model_download.resumable_http_download",
                    side_effect=download_with_small_chunks,
                ),
            ):
                result = download_model_request(request_value, force_http=True)

            self.assertTrue(result.resumed)
            self.assertEqual(server.etag, result.sha256)
            self.assertEqual(payload, destination.read_bytes())
            downloaded_ranges = {
                (start, end) for start, end in server.ranges if end > start
            }
            self.assertNotIn((0, chunk_size - 1), downloaded_ranges)
            self.assertNotIn((chunk_size, chunk_size * 2 - 1), downloaded_ranges)
            self.assertFalse(destination.with_name("model.bin.part").exists())

    def test_xet_result_must_pass_pinned_size_and_sha(self) -> None:
        expected = b"valid-managed-model"
        corrupt = b"x" * len(expected)

        class FakeHuggingFaceHub(types.SimpleNamespace):
            @staticmethod
            def hf_hub_download(**kwargs):  # type: ignore[no-untyped-def]
                if kwargs.get("dry_run"):
                    return types.SimpleNamespace(file_size=len(expected))
                target = Path(kwargs["local_dir"]) / kwargs["filename"]
                target.write_bytes(corrupt)
                return str(target)

        with tempfile.TemporaryDirectory() as temp_dir:
            request_value = ModelDownloadRequest(
                job_id="xet-integrity",
                model_kind="summary:test",
                repo_id="owner/repo",
                destination=temp_dir,
                filenames=("model.gguf",),
                route_policy="direct",
                expected_size_bytes=len(expected),
                expected_sha256=hashlib.sha256(expected).hexdigest(),
            ).normalized()

            with mock.patch.dict(sys.modules, {"huggingface_hub": FakeHuggingFaceHub()}):
                with self.assertRaisesRegex(RuntimeError, "не прошёл проверку"):
                    _download_with_huggingface_xet(
                        request_value,
                        "direct",
                        progress=None,
                        cancel_event=None,
                    )

            destination = Path(temp_dir) / "model.gguf"
            self.assertFalse(destination.exists())
            quarantined = list(Path(temp_dir).glob("model.gguf.corrupt-*"))
            self.assertEqual(1, len(quarantined))
            self.assertEqual(corrupt, quarantined[0].read_bytes())

    def test_truncated_final_skips_xet_and_enters_http_resume(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            destination = Path(temp_dir) / "model.gguf"
            destination.write_bytes(b"valid-prefix")
            request_value = ModelDownloadRequest(
                job_id="resume-before-xet",
                model_kind="summary:test",
                repo_id="owner/repo",
                destination=temp_dir,
                filenames=(destination.name,),
                route_policy="direct",
                expected_size_bytes=100,
            )
            expected_result = mock.Mock()

            with (
                mock.patch(
                    "pretty_listener.model_download._download_with_huggingface_xet"
                ) as xet_download,
                mock.patch(
                    "pretty_listener.model_download._download_request_over_http",
                    return_value=expected_result,
                ) as http_download,
            ):
                result = download_model_request(request_value)

            self.assertIs(expected_result, result)
            xet_download.assert_not_called()
            http_download.assert_called_once()
            self.assertFalse(destination.exists())
            self.assertEqual(
                b"valid-prefix",
                destination.with_name("model.gguf.part").read_bytes(),
            )

    def test_request_defaults_match_fast_profile(self) -> None:
        request = ModelDownloadRequest(
            job_id="job",
            model_kind="stt",
            repo_id="owner/repo",
            destination="models",
        ).normalized()

        self.assertEqual("auto", request.route_policy)
        self.assertEqual("maximum", request.profile)

    def test_dynamic_gguf_resolution_prefers_unsplit_q4_file(self) -> None:
        request = ModelDownloadRequest(
            job_id="summary",
            model_kind="summary",
            repo_id="owner/first",
            repo_candidates=("owner/first", "owner/second"),
            filename_regexes=(r"(?i).*q4[_-]k[_-]m.*\.gguf$",),
            destination="models",
        ).normalized()

        with mock.patch(
            "pretty_listener.model_download._matching_repo_files",
            return_value=[
                "model-q4_k_m-00001-of-00002.gguf",
                "model-Q4_K_M.gguf",
            ],
        ):
            resolved = _resolve_dynamic_request(request, "direct")

        self.assertEqual(("model-Q4_K_M.gguf",), resolved.filenames)
        self.assertEqual((), resolved.allow_patterns)

    def test_route_is_retested_after_three_failed_rounds(self) -> None:
        payload = b"network-recovery" * 4096
        reselect = mock.Mock(return_value="direct")
        with tempfile.TemporaryDirectory() as temp_dir, RangeServer(
            payload,
            fail_range_requests=3,
        ) as server:
            destination = Path(temp_dir) / "model.bin"

            with mock.patch("pretty_listener.model_download.get_logger"):
                resumable_http_download(
                    server.url,
                    destination,
                    route="direct",
                    profile="stable",
                    chunk_size=128 * 1024,
                    route_reselector=reselect,
                )

            self.assertEqual(payload, destination.read_bytes())

        reselect.assert_called_once_with()

    def test_maximum_profile_enables_xet_high_performance(self) -> None:
        with mock.patch.dict(
            "os.environ",
            {"HTTPS_PROXY": "http://proxy.test"},
            clear=True,
        ):
            configure_huggingface_environment("direct", "maximum")

            self.assertEqual("1", os.environ["HF_XET_HIGH_PERFORMANCE"])
            self.assertNotIn("HF_XET_NUM_CONCURRENT_RANGE_GETS", os.environ)
            self.assertEqual("60", os.environ["HF_HUB_DOWNLOAD_TIMEOUT"])
            self.assertEqual("http://proxy.test", os.environ["HTTPS_PROXY"])

    def test_direct_hub_failure_restores_proxy_for_route_reselection(self) -> None:
        with mock.patch.dict(os.environ, {"HTTPS_PROXY": "http://proxy.test"}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "offline"):
                with _huggingface_environment("direct", "maximum"):
                    self.assertNotIn("HTTPS_PROXY", os.environ)
                    raise RuntimeError("offline")
            probe = mock.Mock(side_effect=[
                RouteProbeResult("proxy", 1024, 0.1),
                RouteProbeResult("direct", 0, 0.1, "offline"),
            ])
            route, _ = select_network_route("https://example.test/model", probe=probe)
            self.assertEqual("proxy", route)
            self.assertEqual(2, probe.call_count)

    def test_snapshot_cache_rejects_empty_and_modified_weights_and_repairs(self) -> None:
        payload = {"config.json": b"{}", "tokenizer.json": b"{}", "model.bin": b"valid-model"}
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            for name in payload:
                (directory / name).touch()
            request = ModelDownloadRequest(
                job_id="cache-integrity", model_kind="stt", repo_id="owner/model",
                destination=temp_dir, allow_patterns=("*.json", "*.bin"),
                required_files=tuple(payload), probe_filename="model.bin", route_policy="direct",
            )
            self.assertFalse(model_directory_is_valid(directory, request.required_files))

            def snapshot_download(**kwargs):  # type: ignore[no-untyped-def]
                if kwargs.get("dry_run"):
                    return []
                for name, content in payload.items():
                    if not (directory / name).exists():
                        (directory / name).write_bytes(content)
                return temp_dir

            import huggingface_hub
            with mock.patch.object(huggingface_hub, "snapshot_download", side_effect=snapshot_download):
                self.assertEqual("xet", download_model_request(request).engine)
                self.assertTrue((directory / DIRECTORY_INTEGRITY_FILE).is_file())
                self.assertEqual("cache", download_model_request(request).engine)
                (directory / "model.bin").write_bytes(b"wrong-model")
                self.assertFalse(model_directory_is_valid(directory, request.required_files))
                self.assertEqual("xet", download_model_request(request).engine)
                self.assertEqual(payload["model.bin"], (directory / "model.bin").read_bytes())

    def test_http_snapshot_retry_keeps_verified_files_when_a_later_file_fails(self) -> None:
        payload = b'{"test":"model"}'
        names = ("config.json", "model.bin", "tokenizer.json")
        transferred = []
        with tempfile.TemporaryDirectory() as temp_dir, RangeServer(payload) as server:
            request = ModelDownloadRequest(
                job_id="snapshot-retry", model_kind="stt", repo_id="owner/model",
                destination=temp_dir, allow_patterns=("*.json", "*.bin"),
                required_files=names, probe_filename="model.bin", route_policy="direct",
            )

            def download(**kwargs):  # type: ignore[no-untyped-def]
                name = kwargs["destination"].name
                transferred.append(name)
                if transferred == list(names):
                    raise RuntimeError("connection lost before tokenizer")
                return resumable_http_download(**kwargs)

            with (
                mock.patch("pretty_listener.model_download._matching_repo_files", return_value=list(names)),
                mock.patch("pretty_listener.model_download.huggingface_resolve_url", return_value=server.url),
                mock.patch("pretty_listener.model_download.resumable_http_download", side_effect=download),
            ):
                with self.assertRaisesRegex(RuntimeError, "connection lost"):
                    download_model_request(request, force_http=True)
                result = download_model_request(request, force_http=True)

            self.assertEqual([*names, "tokenizer.json"], transferred)
            self.assertTrue(model_directory_is_valid(Path(result.path), names))

    def test_http_retry_keeps_legacy_weights_skipped_before_partial_manifest(self) -> None:
        payload = b'{"test":"model"}'
        names = ("model.bin", "config.json", "tokenizer.json")
        transferred = []
        with tempfile.TemporaryDirectory() as temp_dir, RangeServer(payload) as server:
            directory = Path(temp_dir)
            (directory / "model.bin").write_bytes(payload)
            metadata = directory / ".cache" / "huggingface" / "download" / "model.bin.metadata"
            metadata.parent.mkdir(parents=True)
            metadata.write_text("commit\n" + hashlib.sha256(payload).hexdigest() + "\n0\n")
            request = ModelDownloadRequest(
                job_id="legacy-retry", model_kind="stt", repo_id="owner/model",
                destination=temp_dir, allow_patterns=("*.json", "*.bin"),
                required_files=names, probe_filename="model.bin", route_policy="direct",
            )

            def download(**kwargs):  # type: ignore[no-untyped-def]
                transferred.append(kwargs["destination"].name)
                if transferred == ["config.json", "tokenizer.json"]:
                    raise RuntimeError("connection lost")
                return resumable_http_download(**kwargs)

            with (
                mock.patch("pretty_listener.model_download._matching_repo_files", return_value=list(names)),
                mock.patch("pretty_listener.model_download.huggingface_resolve_url", return_value=server.url),
                mock.patch("pretty_listener.model_download.resumable_http_download", side_effect=download),
            ):
                with self.assertRaisesRegex(RuntimeError, "connection lost"):
                    download_model_request(request, force_http=True)
                download_model_request(request, force_http=True)
            self.assertEqual(["config.json", "tokenizer.json", "tokenizer.json"], transferred)
            self.assertTrue(model_directory_is_valid(directory, names))

    def test_stalled_xet_service_switches_to_http(self) -> None:
        class FakeProcess:
            def is_alive(self) -> bool:
                return True

        request_value = ModelDownloadRequest(
            job_id="stalled",
            model_kind="stt",
            repo_id="owner/repo",
            destination="models",
        ).normalized()
        service = ModelDownloadService(stall_seconds=0.01)
        service._request = request_value  # type: ignore[attr-defined]
        service._process = FakeProcess()  # type: ignore[assignment]
        service._last_progress_at = time.monotonic() - 1  # type: ignore[attr-defined]

        with (
            mock.patch.object(service, "_terminate_process") as terminate,
            mock.patch.object(service, "_start_process") as restart,
        ):
            events = service.poll_events()

        terminate.assert_called_once_with()
        restart.assert_called_once_with()
        self.assertTrue(service._force_http)  # type: ignore[attr-defined]
        self.assertEqual("fallback", events[0].stage)


if __name__ == "__main__":
    unittest.main()
