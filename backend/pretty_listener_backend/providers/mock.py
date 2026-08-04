from __future__ import annotations

import asyncio
from collections import defaultdict

from .base import ProviderCapabilities, ProviderHealth, ProviderRequest, ProviderResult


class MockSttProvider:
    def __init__(
        self,
        *,
        delay_by_sequence: dict[int, float] | None = None,
        fail_attempts_by_sequence: dict[int, int] | None = None,
        name: str = "mock",
    ) -> None:
        self.delay_by_sequence = delay_by_sequence or {}
        self.fail_attempts_by_sequence = fail_attempts_by_sequence or {}
        self.name = name
        self.attempts: defaultdict[int, int] = defaultdict(int)
        self.cancelled_jobs: set[str] = set()

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            codecs={"wav", "flac", "pcm"},
            languages=set(),
            timestamps=True,
            diarization=False,
            max_duration_seconds=3600,
            batch=True,
        )

    async def healthcheck(self) -> ProviderHealth:
        return ProviderHealth(healthy=True, latency_ms=0, detail="deterministic local provider")

    async def transcribe(self, request: ProviderRequest) -> ProviderResult:
        self.attempts[request.sequence_no] += 1
        delay = self.delay_by_sequence.get(request.sequence_no, 0)
        if delay:
            await asyncio.sleep(delay)
        failures = self.fail_attempts_by_sequence.get(request.sequence_no, 0)
        if self.attempts[request.sequence_no] <= failures:
            raise RuntimeError("mock provider configured failure")

        text = self._text_from_audio(request.audio_bytes, request.sequence_no)
        duration_seconds = len(request.audio_bytes) / max(
            1, request.sample_rate * request.channels * 2
        )
        return ProviderResult(
            text=text,
            language=request.language or "und",
            confidence=1.0,
            usage={"audio_seconds": duration_seconds},
            provider_request_id=f"mock-{request.chunk_id}-{self.attempts[request.sequence_no]}",
        )

    async def cancel(self, provider_job_id: str) -> None:
        self.cancelled_jobs.add(provider_job_id)

    @staticmethod
    def _text_from_audio(audio: bytes, sequence_no: int) -> str:
        if audio.startswith(b"TEXT:"):
            return audio[5:].decode("utf-8", errors="replace").strip()
        if not audio:
            return ""
        return f"Mock transcription {sequence_no}"
