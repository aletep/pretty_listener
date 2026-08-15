from __future__ import annotations

import time

import httpx

from .base import ProviderCapabilities, ProviderHealth, ProviderRequest, ProviderResult


class OpenAICompatibleProvider:
    """Adapter skeleton for OpenAI-compatible audio transcription endpoints."""

    def __init__(
        self,
        endpoint: str,
        model: str,
        api_key: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.model = model
        self._api_key = api_key
        self._transport = transport

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            codecs={"wav", "flac", "pcm", "mp3", "m4a", "webm"},
            languages=set(),
            timestamps=True,
            max_duration_seconds=3600,
            batch=True,
        )

    async def healthcheck(self) -> ProviderHealth:
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=5.0, transport=self._transport) as client:
                response = await client.get(
                    f"{self.endpoint}/models",
                    headers={"Authorization": f"Bearer {self._api_key}"},
                )
                response.raise_for_status()
                body = response.json()
                models = body.get("data") if isinstance(body, dict) else None
                if not isinstance(models, list) or not any(
                    isinstance(item, dict) and item.get("id") == self.model for item in models
                ):
                    raise ValueError("Configured model is absent from provider catalog")
        except (httpx.HTTPError, ValueError) as exc:
            return ProviderHealth(healthy=False, detail=type(exc).__name__)
        return ProviderHealth(
            healthy=True,
            latency_ms=round((time.perf_counter() - started) * 1000),
        )

    async def transcribe(self, request: ProviderRequest) -> ProviderResult:
        extension = "wav" if request.codec == "pcm" else request.codec
        data = {"model": self.model, "response_format": "json"}
        if request.language:
            data["language"] = request.language
        async with httpx.AsyncClient(timeout=None) as client:
            response = await client.post(
                f"{self.endpoint}/audio/transcriptions",
                headers={"Authorization": f"Bearer {self._api_key}"},
                data=data,
                files={
                    "file": (
                        f"chunk.{extension}",
                        request.audio_bytes,
                        request.content_type,
                    )
                },
            )
            response.raise_for_status()
            body = response.json()
        return ProviderResult(
            text=str(body.get("text", "")).strip(),
            language=body.get("language") or request.language,
            provider_request_id=response.headers.get("x-request-id"),
            usage=body.get("usage", {}),
        )

    async def cancel(self, provider_job_id: str) -> None:
        return None
