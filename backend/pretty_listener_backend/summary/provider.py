from __future__ import annotations

from typing import Any, Protocol

import httpx
from pydantic import BaseModel, ConfigDict, Field

from pretty_listener_backend.errors import AppError
from pretty_listener_backend.settings import AppSettings
from pretty_listener_backend.usage import estimate_tokens

DEFAULT_SYSTEM_PROMPT = """You summarize complete conversation transcripts.
Return a concise, factual summary in the transcript's language. Preserve important
decisions, action items, owners, deadlines, open questions, and risks. Do not invent
facts that are absent from the transcript."""


class SummaryProviderResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1)
    provider_name: str
    model: str
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)


class SummaryProvider(Protocol):
    async def healthcheck(self) -> None: ...

    async def summarize(
        self,
        transcript: str,
        *,
        language: str | None = None,
    ) -> SummaryProviderResult: ...


class MockSummaryProvider:
    def __init__(self, model: str = "deterministic-summary") -> None:
        self.model = model

    async def summarize(
        self,
        transcript: str,
        *,
        language: str | None = None,
    ) -> SummaryProviderResult:
        del language
        normalized = transcript.strip()
        excerpt = normalized if len(normalized) <= 2_000 else f"{normalized[:1_997]}..."
        text = f"Summary\n\n{excerpt}"
        return SummaryProviderResult(
            text=text,
            provider_name="mock",
            model=self.model,
            input_tokens=estimate_tokens(transcript),
            output_tokens=estimate_tokens(text),
        )

    async def healthcheck(self) -> None:
        return None


class OpenAICompatibleSummaryProvider:
    def __init__(
        self,
        endpoint: str,
        model: str,
        api_key: str | None,
        *,
        timeout_seconds: float,
        max_output_tokens: int,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds
        self.max_output_tokens = max_output_tokens
        self.transport = transport

    async def summarize(
        self,
        transcript: str,
        *,
        language: str | None = None,
    ) -> SummaryProviderResult:
        system_prompt = DEFAULT_SYSTEM_PROMPT
        if language:
            system_prompt = f"{system_prompt}\nThe requested language hint is: {language}."
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": transcript},
            ],
            "temperature": 0.2,
            "max_tokens": self.max_output_tokens,
        }
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout_seconds,
                transport=self.transport,
            ) as client:
                response = await client.post(
                    f"{self.endpoint}/chat/completions",
                    headers=headers,
                    json=payload,
                )
                response.raise_for_status()
        except httpx.RequestError as exc:
            raise AppError(
                "SUMMARY_PROVIDER_UNAVAILABLE",
                "The remote summary provider is unavailable",
                status_code=503,
                details={"retryable": True, "fallback": "local"},
            ) from exc
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code
            raise AppError(
                "SUMMARY_PROVIDER_UNAVAILABLE",
                "The remote summary provider rejected the request",
                status_code=503,
                details={
                    "retryable": status_code == 429 or status_code >= 500,
                    "provider_status": status_code,
                    "fallback": "local",
                },
            ) from exc

        try:
            body = response.json()
            choices = body["choices"]
            content = choices[0]["message"]["content"]
            text = self._content_text(content).strip()
            if not text:
                raise ValueError("Empty summary")
            usage = body.get("usage") or {}
            input_tokens = self._non_negative_int(
                usage.get("prompt_tokens"),
                estimate_tokens(transcript),
            )
            output_tokens = self._non_negative_int(
                usage.get("completion_tokens"),
                estimate_tokens(text),
            )
        except (IndexError, KeyError, TypeError, ValueError) as exc:
            raise AppError(
                "SUMMARY_PROVIDER_INVALID_RESPONSE",
                "The remote summary provider returned an invalid response",
                status_code=502,
                details={"retryable": True, "fallback": "local"},
            ) from exc
        return SummaryProviderResult(
            text=text,
            provider_name="openai_compatible",
            model=self.model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )

    async def healthcheck(self) -> None:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        async with httpx.AsyncClient(
            timeout=min(self.timeout_seconds, 5.0),
            transport=self.transport,
        ) as client:
            response = await client.get(f"{self.endpoint}/models", headers=headers)
            response.raise_for_status()
            body = response.json()
            models = body.get("data") if isinstance(body, dict) else None
            if not isinstance(models, list) or not any(
                isinstance(item, dict) and item.get("id") == self.model for item in models
            ):
                raise ValueError("Configured summary model is absent from provider catalog")

    @staticmethod
    def _content_text(content: object) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts: list[str] = []
            for item in content:
                if isinstance(item, dict) and isinstance(item.get("text"), str):
                    parts.append(item["text"])
            return "".join(parts)
        raise TypeError("Unsupported summary content")

    @staticmethod
    def _non_negative_int(value: object, fallback: int) -> int:
        if isinstance(value, bool):
            return fallback
        parsed = int(value) if isinstance(value, (int, float, str)) else fallback
        return parsed if parsed >= 0 else fallback


def build_summary_provider(settings: AppSettings) -> SummaryProvider:
    if settings.summary_provider == "mock":
        return MockSummaryProvider(settings.summary_model)
    api_key = settings.summary_api_key.get_secret_value() if settings.summary_api_key else None
    return OpenAICompatibleSummaryProvider(
        settings.summary_endpoint_url,
        settings.summary_model,
        api_key,
        timeout_seconds=settings.summary_timeout_seconds,
        max_output_tokens=settings.summary_max_output_tokens,
    )
