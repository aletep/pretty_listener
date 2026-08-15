from __future__ import annotations

import httpx

from pretty_listener_backend.providers.openai_compatible import OpenAICompatibleProvider


async def test_stt_provider_health_requires_the_configured_model() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/models"
        assert request.headers["Authorization"] == "Bearer provider-secret"
        return httpx.Response(200, json={"data": [{"id": "whisper-large-v3"}]})

    provider = OpenAICompatibleProvider(
        "https://speech.example/v1",
        "whisper-large-v3",
        "provider-secret",
        transport=httpx.MockTransport(handler),
    )
    assert (await provider.healthcheck()).healthy is True


async def test_stt_provider_health_rejects_missing_model_without_leaking_catalog() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": "another-model"}]})

    provider = OpenAICompatibleProvider(
        "https://speech.example/v1",
        "whisper-large-v3",
        "provider-secret",
        transport=httpx.MockTransport(handler),
    )
    health = await provider.healthcheck()

    assert health.healthy is False
    assert health.detail == "ValueError"
