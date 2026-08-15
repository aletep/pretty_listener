from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import httpx

from pretty_listener import cloud
from pretty_listener.cloud import (
    CloudApiClient,
    CloudApiError,
    CloudConfig,
    CloudConfigError,
)


class CloudClientTest(unittest.TestCase):
    def test_source_config_keeps_loopback_development_defaults(self) -> None:
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch.object(cloud, "is_frozen", return_value=False),
            mock.patch.object(
                cloud,
                "resource_path",
                return_value=Path("/missing/cloud-config.json"),
            ),
        ):
            config = CloudConfig.from_environment()

        self.assertEqual("http://127.0.0.1:8000", config.api_base_url)
        self.assertEqual(
            "http://localhost:8080/realms/pretty-listener",
            config.oidc_issuer,
        )
        self.assertEqual(180.0, config.summary_timeout_seconds)

    def test_summary_timeout_has_an_independent_environment_override(self) -> None:
        with (
            mock.patch.dict(
                os.environ,
                {"PRETTY_LISTENER_CLOUD_SUMMARY_TIMEOUT_SECONDS": "245"},
                clear=True,
            ),
            mock.patch.object(cloud, "is_frozen", return_value=False),
            mock.patch.object(
                cloud,
                "resource_path",
                return_value=Path("/missing/cloud-config.json"),
            ),
        ):
            config = CloudConfig.from_environment()

        self.assertEqual(30.0, config.timeout_seconds)
        self.assertEqual(245.0, config.summary_timeout_seconds)

    def test_frozen_config_reads_bundled_production_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "cloud-config.json"
            path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "api_base_url": "https://api.pretty.example/v1",
                        "oidc_issuer": "https://id.pretty.example/realms/app",
                        "oidc_client_id": "pretty-listener-desktop",
                    }
                ),
                encoding="utf-8",
            )
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch.object(cloud, "is_frozen", return_value=True),
                mock.patch.object(cloud, "resource_path", return_value=path),
            ):
                config = CloudConfig.from_environment()

        self.assertEqual("https://api.pretty.example/v1", config.api_base_url)
        self.assertEqual(
            "https://id.pretty.example/realms/app",
            config.oidc_issuer,
        )

    def test_frozen_environment_override_requires_explicit_diagnostic_opt_in(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "cloud-config.json"
            path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "api_base_url": "https://bundled-api.example",
                        "oidc_issuer": "https://bundled-id.example/realms/app",
                        "oidc_client_id": "bundled-client",
                    }
                ),
                encoding="utf-8",
            )
            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "PRETTY_LISTENER_API_BASE_URL": "https://override-api.example",
                        "PRETTY_LISTENER_OIDC_CLIENT_ID": "override-client",
                    },
                    clear=True,
                ),
                mock.patch.object(cloud, "is_frozen", return_value=True),
                mock.patch.object(cloud, "resource_path", return_value=path),
                self.assertRaisesRegex(CloudConfigError, "does not allow cloud endpoint"),
            ):
                CloudConfig.from_environment()

    def test_frozen_diagnostic_override_remains_https_only(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "cloud-config.json"
            path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "api_base_url": "https://bundled-api.example",
                        "oidc_issuer": "https://bundled-id.example/realms/app",
                        "oidc_client_id": "bundled-client",
                    }
                ),
                encoding="utf-8",
            )
            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "PRETTY_LISTENER_API_BASE_URL": "http://override-api.example",
                        "PRETTY_LISTENER_ALLOW_FROZEN_CLOUD_CONFIG_OVERRIDE": "1",
                        "PRETTY_LISTENER_ALLOW_INSECURE_CLOUD_HTTP": "1",
                    },
                    clear=True,
                ),
                mock.patch.object(cloud, "is_frozen", return_value=True),
                mock.patch.object(cloud, "resource_path", return_value=path),
                self.assertRaisesRegex(CloudConfigError, "must use HTTPS"),
            ):
                CloudConfig.from_environment()

            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "PRETTY_LISTENER_API_BASE_URL": "https://override-api.example",
                        "PRETTY_LISTENER_OIDC_CLIENT_ID": "override-client",
                        "PRETTY_LISTENER_ALLOW_FROZEN_CLOUD_CONFIG_OVERRIDE": "1",
                    },
                    clear=True,
                ),
                mock.patch.object(cloud, "is_frozen", return_value=True),
                mock.patch.object(cloud, "resource_path", return_value=path),
            ):
                config = CloudConfig.from_environment()

        self.assertEqual("https://override-api.example", config.api_base_url)
        self.assertEqual("override-client", config.oidc_client_id)

    def test_non_finite_or_unbounded_timeouts_fall_back_to_safe_defaults(self) -> None:
        with (
            mock.patch.dict(
                os.environ,
                {
                    "PRETTY_LISTENER_CLOUD_TIMEOUT_SECONDS": "inf",
                    "PRETTY_LISTENER_CLOUD_SUMMARY_TIMEOUT_SECONDS": "999999",
                },
                clear=True,
            ),
            mock.patch.object(cloud, "is_frozen", return_value=False),
            mock.patch.object(
                cloud,
                "resource_path",
                return_value=Path("/missing/cloud-config.json"),
            ),
        ):
            config = CloudConfig.from_environment()

        self.assertEqual(30.0, config.timeout_seconds)
        self.assertEqual(180.0, config.summary_timeout_seconds)

    def test_frozen_config_fails_closed_when_bundle_is_missing(self) -> None:
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch.object(cloud, "is_frozen", return_value=True),
            mock.patch.object(
                cloud,
                "resource_path",
                return_value=Path("/missing/cloud-config.json"),
            ),
            self.assertRaisesRegex(CloudConfigError, "no bundled cloud configuration"),
        ):
            CloudConfig.from_environment()

    def test_bundled_config_rejects_non_production_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "cloud-config.json"
            path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "api_base_url": "https://api.example.invalid",
                        "oidc_issuer": "https://id.example.invalid/realms/app",
                        "oidc_client_id": "pretty-listener-desktop",
                    }
                ),
                encoding="utf-8",
            )
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch.object(cloud, "is_frozen", return_value=True),
                mock.patch.object(cloud, "resource_path", return_value=path),
                self.assertRaisesRegex(CloudConfigError, "production HTTPS endpoint"),
            ):
                CloudConfig.from_environment()

    def test_config_allows_loopback_http_but_rejects_public_http(self) -> None:
        local = CloudConfig(
            api_base_url="http://127.0.0.1:8000/",
            oidc_issuer="http://localhost:8080/realms/pretty-listener/",
        ).normalized()

        self.assertEqual("http://127.0.0.1:8000", local.api_base_url)
        self.assertEqual(
            "http://localhost:8080/realms/pretty-listener",
            local.oidc_issuer,
        )
        with self.assertRaises(CloudConfigError):
            CloudConfig(
                api_base_url="http://api.example.test",
                oidc_issuer="https://id.example.test/realms/app",
            ).normalized()

    def test_request_adds_bearer_and_returns_json(self) -> None:
        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(200, json={"ready": True})

        transport = httpx.MockTransport(handler)
        http_client = httpx.Client(transport=transport)
        client = CloudApiClient(
            CloudConfig(
                api_base_url="https://api.example.test",
                oidc_issuer="https://id.example.test/realms/app",
            ),
            access_token=lambda: "access-secret",
            client=http_client,
        )
        try:
            payload = client.request(
                "post",
                "/v1/sessions",
                json={"name": "call"},
                headers={"Authorization": "Bearer attacker", "X-Test": "yes"},
            )
        finally:
            http_client.close()

        self.assertEqual({"ready": True}, payload)
        self.assertEqual("https://api.example.test/v1/sessions", str(captured[0].url))
        self.assertEqual("Bearer access-secret", captured[0].headers["Authorization"])
        self.assertEqual("yes", captured[0].headers["X-Test"])

    def test_request_can_override_timeout_without_changing_client_default(self) -> None:
        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(200, json={})

        http_client = httpx.Client(
            timeout=30.0,
            transport=httpx.MockTransport(handler),
        )
        client = CloudApiClient(
            CloudConfig(
                api_base_url="https://api.example.test",
                oidc_issuer="https://id.example.test/realms/app",
            ),
            client=http_client,
        )
        try:
            client.request("POST", "/v1/slow", json={}, timeout=180.0)
        finally:
            http_client.close()

        timeout = captured[0].extensions["timeout"]
        self.assertEqual(180.0, timeout["connect"])
        self.assertEqual(180.0, timeout["read"])

    def test_unauthorized_response_refreshes_and_retries_exactly_once(self) -> None:
        authorizations: list[str] = []
        refresh_calls: list[None] = []

        def handler(request: httpx.Request) -> httpx.Response:
            authorizations.append(request.headers.get("Authorization", ""))
            if len(authorizations) == 1:
                return httpx.Response(
                    401,
                    json={"code": "AUTH_REQUIRED", "message": "expired"},
                )
            return httpx.Response(200, json=[{"id": "ok"}])

        def refresh() -> str:
            refresh_calls.append(None)
            return "new-token"

        http_client = httpx.Client(transport=httpx.MockTransport(handler))
        client = CloudApiClient(
            CloudConfig(
                api_base_url="https://api.example.test",
                oidc_issuer="https://id.example.test/realms/app",
            ),
            access_token=lambda: "old-token",
            refresh_access_token=refresh,
            client=http_client,
        )
        try:
            payload = client.request("GET", "/v1/me")
        finally:
            http_client.close()

        self.assertEqual([{"id": "ok"}], payload)
        self.assertEqual([None], refresh_calls)
        self.assertEqual(["Bearer old-token", "Bearer new-token"], authorizations)

    def test_second_unauthorized_response_is_not_retried(self) -> None:
        request_count = 0
        refresh_count = 0

        def handler(_request: httpx.Request) -> httpx.Response:
            nonlocal request_count
            request_count += 1
            return httpx.Response(
                401,
                json={"code": "AUTH_REQUIRED", "message": "still expired"},
            )

        def refresh() -> str:
            nonlocal refresh_count
            refresh_count += 1
            return "new-token"

        http_client = httpx.Client(transport=httpx.MockTransport(handler))
        client = CloudApiClient(
            CloudConfig(
                api_base_url="https://api.example.test",
                oidc_issuer="https://id.example.test/realms/app",
            ),
            access_token=lambda: "old-token",
            refresh_access_token=refresh,
            client=http_client,
        )
        try:
            with self.assertRaises(CloudApiError) as raised:
                client.request("GET", "/v1/me")
        finally:
            http_client.close()

        self.assertEqual(2, request_count)
        self.assertEqual(1, refresh_count)
        self.assertEqual("AUTH_REQUIRED", raised.exception.code)
        self.assertEqual(401, raised.exception.status_code)

    def test_auth_provider_failure_uses_cloud_error_contract(self) -> None:
        class ProviderError(RuntimeError):
            code = "AUTH_INVALID_GRANT"
            message = "The saved session expired"
            retryable = False

        def access_token() -> str:
            raise ProviderError()

        http_client = httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(200))
        )
        client = CloudApiClient(
            CloudConfig(
                api_base_url="https://api.example.test",
                oidc_issuer="https://id.example.test/realms/app",
            ),
            access_token=access_token,
            client=http_client,
        )
        try:
            with self.assertRaises(CloudApiError) as raised:
                client.request("GET", "/v1/me")
        finally:
            http_client.close()

        self.assertEqual("AUTH_INVALID_GRANT", raised.exception.code)
        self.assertEqual("The saved session expired", raised.exception.message)
        self.assertEqual(401, raised.exception.status_code)
        self.assertFalse(raised.exception.retryable)

    def test_backend_error_contract_and_quota_retryability_are_preserved(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                429,
                json={
                    "code": "MONTHLY_AUDIO_QUOTA_EXCEEDED",
                    "message": "quota reached",
                    "details": {"remaining": 0},
                    "request_id": "request-1",
                },
            )

        http_client = httpx.Client(transport=httpx.MockTransport(handler))
        client = CloudApiClient(
            CloudConfig(
                api_base_url="https://api.example.test",
                oidc_issuer="https://id.example.test/realms/app",
            ),
            client=http_client,
        )
        try:
            with self.assertRaises(CloudApiError) as raised:
                client.request("POST", "/v1/transcription/sessions", json={})
        finally:
            http_client.close()

        error = raised.exception
        self.assertEqual("MONTHLY_AUDIO_QUOTA_EXCEEDED", error.code)
        self.assertEqual("quota reached", error.message)
        self.assertEqual(429, error.status_code)
        self.assertEqual({"remaining": 0, "request_id": "request-1"}, error.details)
        self.assertFalse(error.retryable)

    def test_upload_uses_presigned_headers_without_bearer(self) -> None:
        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(200)

        http_client = httpx.Client(transport=httpx.MockTransport(handler))
        client = CloudApiClient(
            CloudConfig(
                api_base_url="https://api.example.test",
                oidc_issuer="https://id.example.test/realms/app",
            ),
            access_token=lambda: "must-not-leak",
            client=http_client,
        )
        try:
            client.upload(
                "https://objects.example.test/audio?id=one",
                b"audio-bytes",
                {"Content-Type": "audio/wav", "Authorization": "bad"},
            )
        finally:
            http_client.close()

        self.assertEqual("PUT", captured[0].method)
        self.assertEqual(b"audio-bytes", captured[0].content)
        self.assertNotIn("Authorization", captured[0].headers)
        self.assertEqual("audio/wav", captured[0].headers["Content-Type"])

    def test_relative_api_path_cannot_escape_configured_origin(self) -> None:
        http_client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200)))
        client = CloudApiClient(
            CloudConfig(
                api_base_url="https://api.example.test",
                oidc_issuer="https://id.example.test/realms/app",
            ),
            client=http_client,
        )
        try:
            with self.assertRaises(ValueError):
                client.request("GET", "https://evil.example.test/v1/me")
            with self.assertRaises(ValueError):
                client.request("GET", "//evil.example.test/v1/me")
        finally:
            http_client.close()


if __name__ == "__main__":
    unittest.main()
