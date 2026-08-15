from __future__ import annotations

import asyncio
import base64
import contextlib
import importlib.util
import json
import socket
import sys
import threading
import time
import uuid
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request, Response

from pretty_listener_backend.auth.dependencies import AuthPrincipal, get_principal
from pretty_listener_backend.main import create_app
from pretty_listener_backend.settings import AppSettings
from pretty_listener_backend.storage import InMemoryObjectStorage, PresignedUpload
from pretty_listener_backend.transcription.worker import TranscriptionWorker


def _load_desktop_package() -> None:
    """Load the sibling editable package when running in the backend venv."""

    if "pretty_listener" in sys.modules:
        return
    desktop_root = Path(__file__).resolve().parents[2] / "desktop"
    spec = importlib.util.spec_from_file_location(
        "pretty_listener",
        desktop_root / "__init__.py",
        submodule_search_locations=[str(desktop_root)],
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("Could not load the desktop package")
    module = importlib.util.module_from_spec(spec)
    sys.modules["pretty_listener"] = module
    spec.loader.exec_module(module)


_load_desktop_package()

from pretty_listener.auth import OidcAuthClient  # noqa: E402
from pretty_listener.cloud import CloudApiClient, CloudApiError, CloudConfig  # noqa: E402
from pretty_listener.cloud_processing import (  # noqa: E402
    CloudDialogMappingStore,
    CloudProcessingError,
    CloudProcessingService,
)
from pretty_listener.credential_store import MemoryCredentialStore  # noqa: E402
from pretty_listener.models import AudioBatch, Utterance  # noqa: E402


class _HttpObjectStorage(InMemoryObjectStorage):
    """Expose the in-memory store through real presigned HTTP PUT URLs."""

    def __init__(self, base_url: str) -> None:
        super().__init__()
        self.base_url = base_url.rstrip("/")
        self.upload_keys: dict[str, str] = {}
        self.upload_authorizations: list[str | None] = []

    async def prepare_upload(
        self,
        key: str,
        *,
        content_type: str,
        expires_in: int,
        metadata: dict[str, str],
    ) -> PresignedUpload:
        token = uuid.uuid4().hex
        self.upload_keys[token] = key
        self.content_types[key] = content_type
        self.object_metadata[key] = dict(metadata)
        return PresignedUpload(
            url=f"{self.base_url}/_integration/uploads/{token}",
            method="PUT",
            headers={"Content-Type": content_type},
            expires_in=expires_in,
        )


def _integration_app(settings: AppSettings, base_url: str) -> FastAPI:
    app = create_app(settings)

    async def principal_override() -> AuthPrincipal:
        return AuthPrincipal(
            subject="desktop-http-user",
            roles=frozenset({"user"}),
            claims={
                "name": "Desktop HTTP User",
                "email": "desktop-http@example.test",
                "preferred_username": "desktop-http",
            },
        )

    app.dependency_overrides[get_principal] = principal_override
    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def integration_lifespan(application: FastAPI) -> AsyncIterator[None]:
        async with original_lifespan(application):
            storage = _HttpObjectStorage(base_url)
            application.state.object_storage = storage
            application.state.integration_worker_errors = []
            worker = TranscriptionWorker(
                application.state.database.session_factory,
                settings,
                storage,
            )

            async def consume_transcription_events() -> None:
                while True:
                    message = await application.state.event_bus.queue.get()
                    if message.topic != settings.kafka_chunks_topic:
                        continue
                    try:
                        await worker.process(message.value)
                    except Exception as exc:  # pragma: no cover - surfaced by assertion
                        application.state.integration_worker_errors.append(exc)

            worker_task = asyncio.create_task(consume_transcription_events())
            try:
                yield
            finally:
                worker_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await worker_task

    app.router.lifespan_context = integration_lifespan

    @app.put("/_integration/uploads/{token}", status_code=204)
    async def upload(token: str, request: Request) -> Response:
        storage = request.app.state.object_storage
        if not isinstance(storage, _HttpObjectStorage) or token not in storage.upload_keys:
            return Response(status_code=404)
        storage.upload_authorizations.append(request.headers.get("Authorization"))
        key = storage.upload_keys[token]
        await storage.put(
            key,
            await request.body(),
            content_type=request.headers.get("Content-Type", "application/octet-stream"),
        )
        return Response(status_code=204)

    return app


@pytest.fixture
def desktop_http_backend(tmp_path: Path) -> Iterator[tuple[str, FastAPI]]:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    port = int(listener.getsockname()[1])
    base_url = f"http://127.0.0.1:{port}"
    settings = AppSettings(
        environment="test",
        auth_mode="development",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'desktop-http.sqlite3'}",
        auto_create_schema=True,
        object_storage_backend="memory",
        event_bus_backend="memory",
        redis_enabled=False,
        voiceprint_master_key=base64.b64encode(b"v" * 32).decode(),
        cursor_signing_key="desktop-http-integration-cursor-key",
        verify_uploaded_objects=True,
        trusted_hosts=["127.0.0.1", "localhost"],
        log_level="WARNING",
    )
    app = _integration_app(settings, base_url)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            log_level="warning",
            access_log=False,
            lifespan="on",
        )
    )
    thread = threading.Thread(
        target=server.run,
        kwargs={"sockets": [listener]},
        name="desktop-http-integration-backend",
        daemon=True,
    )
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.01)
    if not server.started:
        server.should_exit = True
        thread.join(timeout=5)
        listener.close()
        raise RuntimeError("The integration backend did not start")
    try:
        yield base_url, app
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()
        if thread.is_alive():
            raise RuntimeError("The integration backend did not stop")


def test_desktop_cloud_pipeline_over_real_http(
    desktop_http_backend: tuple[str, FastAPI],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_url, app = desktop_http_backend
    # Reproduce desktops that have a global proxy but no loopback exception.
    # The default CloudApiClient must still connect directly to 127.0.0.1.
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)

    config = CloudConfig(
        api_base_url=base_url,
        oidc_issuer=f"{base_url}/oidc",
        oidc_client_id="desktop-http-integration",
        timeout_seconds=5,
    )
    api = CloudApiClient(config, access_token=lambda: "integration-token")
    service = CloudProcessingService(
        api,
        CloudDialogMappingStore(tmp_path / "cloud-dialog-mapping.json"),
        account_key="desktop-http-user",
        poll_interval_seconds=0.01,
        poll_timeout_seconds=10,
    )
    try:
        profile = api.request("GET", "/v1/me")
        assert isinstance(profile, dict)
        assert profile["claims"]["email"] == "desktop-http@example.test"
        assert profile["usage"]["audio"]["used"] == 0

        initial_usage = api.request("GET", "/v1/me/usage")
        assert isinstance(initial_usage, dict)
        assert initial_usage == profile["usage"]

        started_at = time.time() - 2
        batch = AudioBatch(
            source="self",
            started_at=started_at,
            ended_at=started_at + 1,
            sample_rate=16_000,
            pcm_bytes=b"\x00\x00" * 16_000,
            device_name="integration-microphone",
        )
        transcription = service.start_transcription(
            41,
            "Real HTTP dialog",
            kind="live",
            language="en",
            started_at=started_at,
        )
        uploaded = transcription.submit_audio(batch)
        assert uploaded.sequence_no == 0
        assert uploaded.size_bytes > len(batch.pcm_bytes)

        results = transcription.finish(timeout_seconds=10)
        assert len(results) == 1
        assert results[0].text == "Mock transcription 0"
        assert results[0].source == "self"
        assert results[0].device_name == "integration-microphone"

        session_status = api.request(
            "GET",
            f"/v1/transcription/sessions/{uploaded.session_id}",
        )
        assert isinstance(session_status, dict)
        assert session_status["state"] == "completed"
        assert session_status["accepted_chunks"] == 1
        assert session_status["completed_chunks"] == 1
        raw_results = api.request(
            "GET",
            f"/v1/transcription/sessions/{uploaded.session_id}/results",
        )
        assert isinstance(raw_results, dict)
        assert raw_results["items"][0]["text"] == "Mock transcription 0"

        transcript_lines = (
            "First exact integration line.",
            "Second exact integration line with the final decision.",
        )
        utterances = [
            Utterance(
                id=index,
                source="self" if index == 1 else "remote",
                started_at=started_at + index,
                ended_at=started_at + index + 0.5,
                recognized_at=started_at + index + 1,
                language="en",
                language_probability=1.0,
                text=text,
                duration_ms=500,
                dialog_id=41,
                speaker_display_name="Alice" if index == 2 else None,
            )
            for index, text in enumerate(transcript_lines, start=1)
        ]
        summary = service.summarize(
            41,
            "Real HTTP dialog",
            utterances,
            language="en",
        )
        assert summary.source_utterance_count == 2
        assert all(line in summary.text for line in transcript_lines)
        assert summary.dialog_id == transcription.cloud_dialog_id

        final_usage = api.request("GET", "/v1/me/usage")
        assert isinstance(final_usage, dict)
        assert final_usage["audio"]["used"] == uploaded.size_bytes
        assert final_usage["summary"]["used"] > 0
        storage = app.state.object_storage
        assert isinstance(storage, _HttpObjectStorage)
        assert storage.upload_authorizations == [None]
        assert app.state.integration_worker_errors == []
    finally:
        service.close()


def test_desktop_reconciles_lost_complete_upload_response_over_real_http(
    desktop_http_backend: tuple[str, FastAPI],
    tmp_path: Path,
) -> None:
    base_url, app = desktop_http_backend

    class LoseFirstCompleteResponseApi(CloudApiClient):
        def __init__(self) -> None:
            super().__init__(
                CloudConfig(
                    api_base_url=base_url,
                    oidc_issuer=f"{base_url}/oidc",
                    oidc_client_id="desktop-http-integration",
                    timeout_seconds=5,
                ),
                access_token=lambda: "integration-token",
            )
            self.lose_next_complete_response = True

        def request(
            self,
            method: str,
            path: str,
            json: object | None = None,
            content: bytes | str | None = None,
            headers: Mapping[str, str] | None = None,
            timeout: float | httpx.Timeout | None = None,
        ) -> object:
            response = super().request(
                method,
                path,
                json=json,
                content=content,
                headers=headers,
                timeout=timeout,
            )
            if self.lose_next_complete_response and path.endswith(":complete-upload"):
                self.lose_next_complete_response = False
                raise CloudApiError(
                    "CLOUD_NETWORK_ERROR",
                    "response was lost after the server committed it",
                    retryable=True,
                )
            return response

    api = LoseFirstCompleteResponseApi()
    service = CloudProcessingService(
        api,
        CloudDialogMappingStore(tmp_path / "lost-response-mapping.json"),
        account_key="desktop-http-user",
    )
    started_at = time.time() - 2
    batch = AudioBatch(
        source="self",
        started_at=started_at,
        ended_at=started_at + 1,
        sample_rate=16_000,
        pcm_bytes=b"\x00\x00" * 8_000,
        device_name="retry-microphone",
    )
    try:
        transcription = service.start_transcription(
            42,
            "Lost response dialog",
            kind="live",
            started_at=started_at,
        )
        with pytest.raises(CloudProcessingError, match="response was lost"):
            transcription.submit_audio(batch)
        assert transcription.next_sequence_no == 0

        uploaded = transcription.submit_audio(batch)
        session_status = api.request(
            "GET",
            f"/v1/transcription/sessions/{uploaded.session_id}",
        )

        assert uploaded.sequence_no == 0
        assert transcription.uploaded_sequences == (0,)
        assert isinstance(session_status, dict)
        assert session_status["accepted_chunks"] == 1
        storage = app.state.object_storage
        assert isinstance(storage, _HttpObjectStorage)
        assert len(storage.upload_authorizations) == 1
        assert app.state.integration_worker_errors == []
        transcription.cancel_best_effort()
    finally:
        service.close()


def test_desktop_oidc_discovery_bypasses_proxy_for_loopback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    issuer_ref: dict[str, str] = {}

    class DiscoveryHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            issuer = issuer_ref["issuer"]
            if self.path != "/realms/integration/.well-known/openid-configuration":
                self.send_error(404)
                return
            body = json.dumps(
                {
                    "issuer": issuer,
                    "authorization_endpoint": f"{issuer}/auth",
                    "token_endpoint": f"{issuer}/token",
                    "jwks_uri": f"{issuer}/certs",
                    "userinfo_endpoint": f"{issuer}/userinfo",
                    "revocation_endpoint": f"{issuer}/revoke",
                    "id_token_signing_alg_values_supported": ["RS256"],
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), DiscoveryHandler)
    issuer = f"http://127.0.0.1:{server.server_port}/realms/integration"
    issuer_ref["issuer"] = issuer
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    client = OidcAuthClient(
        CloudConfig(
            api_base_url=f"http://127.0.0.1:{server.server_port}",
            oidc_issuer=issuer,
            oidc_client_id="desktop-http-integration",
            timeout_seconds=2,
        ),
        MemoryCredentialStore(),
    )
    try:
        discovery = client._discover()
        assert discovery.issuer == issuer
        assert discovery.token_endpoint == f"{issuer}/token"
    finally:
        client.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
