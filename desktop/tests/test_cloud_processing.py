from __future__ import annotations

import io
import json
import tempfile
import unittest
import uuid
import wave
from pathlib import Path
from typing import Any

from pretty_listener.cloud_processing import (
    CloudDialogMappingStore,
    CloudFailureKind,
    CloudFallbackAction,
    CloudProcessingError,
    CloudProcessingService,
    build_full_transcript,
    pcm16_to_wav,
)
from pretty_listener.models import AudioBatch, SpeakerTurn, Utterance


class FakeCloudApiError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int,
        details: dict[str, object] | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}
        self.retryable = retryable


class FakeCloudApi:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.uploads: list[tuple[str, bytes, dict[str, str]]] = []
        self.dialog_ids: set[str] = set()
        self.session_id = str(uuid.uuid4())
        self.prepared: dict[int, dict[str, Any]] = {}
        self.closed = False
        self.finish_state = "processing"
        self.failure: tuple[str, FakeCloudApiError] | None = None

    def request(
        self,
        method: str,
        path: str,
        json: object | None = None,
        content: bytes | str | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> object:
        del content
        record = {
            "method": method,
            "path": path,
            "json": json,
            "headers": dict(headers or {}),
            "timeout": timeout,
        }
        self.calls.append(record)
        if self.failure is not None and self.failure[0] in path:
            error = self.failure[1]
            self.failure = None
            raise error
        if method == "POST" and path == "/v1/dialogs":
            assert isinstance(json, dict)
            dialog_id = str(json["id"])
            self.dialog_ids.add(dialog_id)
            return {"id": dialog_id, **json}
        if method == "POST" and path == "/v1/transcription/sessions":
            return {"id": self.session_id, "state": "accepting"}
        if method == "POST" and path.endswith("/chunks:prepare"):
            assert isinstance(json, dict)
            sequence = int(json["sequence_no"])
            self.prepared[sequence] = dict(json)
            chunk_id = str(json["id"])
            return {
                "chunk": {"id": chunk_id, "sequence_no": sequence},
                "upload_url": f"https://uploads.example/{chunk_id}",
                "headers": {"Content-Type": "audio/wav", "x-test": "yes"},
            }
        if method == "POST" and path.endswith(":complete-upload"):
            return {"state": "queued"}
        if method == "POST" and path.endswith(":finish"):
            return {
                "id": self.session_id,
                "state": self.finish_state,
                "accepted_chunks": len(self.prepared),
                "completed_chunks": 0,
                "failed_chunks": 0,
                "empty_chunks": 0,
            }
        if method == "POST" and path.endswith(":cancel"):
            return {"session": {"id": self.session_id, "state": "cancelled"}}
        if method == "GET" and path.endswith(f"/{self.session_id}"):
            return {
                "id": self.session_id,
                "state": "completed",
                "accepted_chunks": len(self.prepared),
                "completed_chunks": len(self.prepared),
                "failed_chunks": 0,
                "empty_chunks": 0,
            }
        if method == "GET" and path.endswith("/results"):
            return {
                "session_id": self.session_id,
                "items": [
                    {
                        "sequence_no": sequence,
                        "source": payload["source"],
                        "started_at": payload["audio_started_at"],
                        "ended_at": payload["audio_ended_at"],
                        "recognized_at": payload["audio_ended_at"],
                        "language": "ru",
                        "language_probability": 0.99,
                        "text": f"remote text {sequence}",
                        "device_name": payload["device_name"],
                    }
                    for sequence, payload in sorted(self.prepared.items())
                ],
            }
        if method == "POST" and path.endswith("/summary-jobs"):
            assert isinstance(json, dict)
            dialog_id = path.split("/")[3]
            return {
                "id": str(uuid.uuid4()),
                "dialog_id": dialog_id,
                "model": "cloud-model",
                "model_label": "Cloud model",
                "prompt_version": "desktop-full-transcript-v1",
                "text": "Cloud summary",
                "source_utterance_count": json["source_utterance_count"],
                "completed_at": "2026-08-12T10:00:00Z",
            }
        raise AssertionError(f"Unexpected fake request: {method} {path}")

    def upload(
        self,
        url: str,
        data: bytes,
        headers: dict[str, str] | None = None,
    ) -> None:
        if self.failure is not None and self.failure[0] == "upload":
            error = self.failure[1]
            self.failure = None
            raise error
        self.uploads.append((url, bytes(data), dict(headers or {})))

    def close(self) -> None:
        self.closed = True


class LostCompleteResponseApi(FakeCloudApi):
    def __init__(self) -> None:
        super().__init__()
        self.committed_sequences: set[int] = set()
        self.lose_next_complete_response = True

    def request(
        self,
        method: str,
        path: str,
        json: object | None = None,
        content: bytes | str | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> object:
        if method == "POST" and path.endswith("/chunks:prepare"):
            assert isinstance(json, dict)
            sequence = int(json["sequence_no"])
            if sequence in self.committed_sequences:
                self.calls.append(
                    {
                        "method": method,
                        "path": path,
                        "json": json,
                        "headers": dict(headers or {}),
                        "timeout": timeout,
                    }
                )
                raise FakeCloudApiError(
                    "CHUNK_UPLOAD_ALREADY_COMPLETED",
                    "upload already confirmed",
                    status_code=409,
                    details={"chunk_state": "queued"},
                )
        if method == "POST" and path.endswith(":complete-upload"):
            chunk_id = path.rsplit("/", 1)[-1].removesuffix(":complete-upload")
            for sequence, prepared in self.prepared.items():
                if str(prepared["id"]) == chunk_id:
                    self.committed_sequences.add(sequence)
                    break
            if self.lose_next_complete_response:
                self.lose_next_complete_response = False
                self.calls.append(
                    {
                        "method": method,
                        "path": path,
                        "json": json,
                        "headers": dict(headers or {}),
                        "timeout": timeout,
                    }
                )
                raise FakeCloudApiError(
                    "CLOUD_NETWORK_ERROR",
                    "response was lost after commit",
                    status_code=0,
                    retryable=True,
                )
        return super().request(
            method,
            path,
            json=json,
            content=content,
            headers=headers,
            timeout=timeout,
        )


def audio_batch(
    source: str = "self",
    *,
    started_at: float = 1_786_531_200.0,
    device_name: str | None = "microphone",
) -> AudioBatch:
    return AudioBatch(
        source=source,  # type: ignore[arg-type]
        started_at=started_at,
        ended_at=started_at + 0.25,
        sample_rate=16_000,
        pcm_bytes=b"\x01\x00\x02\x00\x03\x00\x04\x00",
        device_name=device_name,
        speaker_voiceprint=[0.1, 0.2],
        local_cluster_id=7,
    )


def utterance(
    identifier: int,
    text: str,
    *,
    source: str = "self",
    speaker: str | None = None,
) -> Utterance:
    started_at = 1_786_531_200.0 + identifier
    return Utterance(
        id=identifier,
        source=source,  # type: ignore[arg-type]
        started_at=started_at,
        ended_at=started_at + 1,
        recognized_at=started_at + 2,
        language="ru",
        language_probability=0.9,
        text=text,
        duration_ms=1_000,
        dialog_id=11,
        speaker_display_name=speaker,
    )


class CloudDialogMappingStoreTest(unittest.TestCase):
    def test_mapping_is_atomic_persistent_and_account_scoped(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "cloud-map.json"
            store = CloudDialogMappingStore(path)
            first = store.reserve(
                "alice-subject",
                11,
                title="Planning",
                started_at="2026-08-12T10:00:00Z",
            )
            self.assertIsNone(store.get("alice-subject", 11))
            store.confirm("alice-subject", 11, first.cloud_dialog_id)

            reopened = CloudDialogMappingStore(path)
            self.assertEqual(first.cloud_dialog_id, reopened.get("alice-subject", 11))
            self.assertIsNone(reopened.get("bob-subject", 11))
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(1, payload["schema_version"])
            self.assertNotIn("alice-subject", path.read_text(encoding="utf-8"))
            self.assertEqual([], list(path.parent.glob("*.tmp")))

    def test_corrupt_mapping_is_not_silently_replaced(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "cloud-map.json"
            path.write_text("{broken", encoding="utf-8")
            store = CloudDialogMappingStore(path)
            with self.assertRaises(CloudProcessingError) as caught:
                store.get("alice", 1)
            self.assertEqual(CloudFailureKind.LOCAL_STATE, caught.exception.kind)
            self.assertEqual("{broken", path.read_text(encoding="utf-8"))


class CloudProcessingServiceTest(unittest.TestCase):
    def service(
        self,
        api: FakeCloudApi,
        directory: str,
        *,
        account_key: str = "alice",
    ) -> CloudProcessingService:
        return CloudProcessingService(
            api,  # type: ignore[arg-type]
            CloudDialogMappingStore(Path(directory) / "cloud-map.json"),
            account_key=account_key,
            poll_interval_seconds=0,
            sleep=lambda _seconds: None,
        )

    def test_long_lived_session_uses_one_global_sequence_for_all_sources(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            api = FakeCloudApi()
            service = self.service(api, temporary)
            session = service.start_transcription(
                11,
                "Planning",
                kind="live_batch",
                started_at=1_786_531_200,
            )
            first = session.submit_audio(audio_batch("self"))
            second = session.submit_audio(
                audio_batch("remote", started_at=1_786_531_201, device_name="loopback")
            )
            results = session.finish()

            self.assertEqual((0, 1), (first.sequence_no, second.sequence_no))
            self.assertEqual([0, 1], sorted(api.prepared))
            self.assertEqual(["self", "remote"], [item.source for item in results])
            self.assertEqual(["remote text 0", "remote text 1"], [item.text for item in results])
            self.assertEqual(2, len(api.uploads))
            for _url, wav_bytes, headers in api.uploads:
                self.assertEqual(b"RIFF", wav_bytes[:4])
                self.assertEqual("audio/wav", headers["Content-Type"])
                with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
                    self.assertEqual(1, wav.getnchannels())
                    self.assertEqual(2, wav.getsampwidth())
                    self.assertEqual(16_000, wav.getframerate())
                    self.assertEqual(b"\x01\x00\x02\x00\x03\x00\x04\x00", wav.readframes(4))

    def test_lost_complete_response_retries_same_chunk_without_reupload(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            api = LostCompleteResponseApi()
            service = self.service(api, temporary)
            session = service.start_transcription(11, "Planning", kind="live_batch")

            with self.assertRaises(CloudProcessingError) as caught:
                session.submit_audio(audio_batch())
            self.assertEqual("CLOUD_NETWORK_ERROR", caught.exception.code)
            self.assertEqual(0, session.next_sequence_no)

            uploaded = session.submit_audio(audio_batch())

            self.assertEqual(0, uploaded.sequence_no)
            self.assertEqual((0,), session.uploaded_sequences)
            self.assertEqual(1, len(api.uploads))
            prepare_calls = [
                call for call in api.calls if call["path"].endswith("/chunks:prepare")
            ]
            complete_calls = [
                call for call in api.calls if call["path"].endswith(":complete-upload")
            ]
            self.assertEqual(2, len(prepare_calls))
            self.assertEqual(2, len(complete_calls))
            self.assertEqual(
                prepare_calls[0]["json"]["id"],
                prepare_calls[1]["json"]["id"],
            )

    def test_dialog_creation_is_cached_across_services(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            api = FakeCloudApi()
            first = self.service(api, temporary)
            first_id = first.ensure_cloud_dialog(
                11,
                "Planning",
                started_at=1_786_531_200,
            )
            second = self.service(api, temporary)
            second_id = second.ensure_cloud_dialog(
                11,
                "Renamed locally",
                started_at=1_786_531_300,
            )
            creates = [call for call in api.calls if call["path"] == "/v1/dialogs"]
            self.assertEqual(first_id, second_id)
            self.assertEqual(1, len(creates))

    def test_transcribe_audio_returns_local_metadata_with_cloud_text(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            api = FakeCloudApi()
            service = self.service(api, temporary)
            turn = SpeakerTurn(
                source="remote",
                started_at=1_786_531_200,
                ended_at=1_786_531_201,
                sample_rate=16_000,
                pcm_bytes=b"\x00\x00" * 20,
                device_name="loopback",
                speaker_voiceprint=[0.1],
                clustering_voiceprint=[0.2],
                local_cluster_id=42,
            )
            result = service.transcribe_audio(11, "Planning", turn, "media_import")
            self.assertEqual("remote text 0", result.text)
            self.assertEqual([0.1], result.speaker_voiceprint)
            self.assertEqual([0.2], result.clustering_voiceprint)
            self.assertEqual(42, result.local_cluster_id)
            self.assertEqual("loopback", result.device_name)

    def test_summary_sends_the_entire_transcript_in_one_request(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            api = FakeCloudApi()
            service = self.service(api, temporary)
            utterances = [
                utterance(1, "First line\nwith exact second line"),
                utterance(2, "Reply with a unique tail", source="remote", speaker="Alice"),
                utterance(3, "   "),
            ]
            expected, expected_count = build_full_transcript(utterances)
            result = service.summarize(11, "Planning", utterances, language="ru")

            calls = [call for call in api.calls if call["path"].endswith("/summary-jobs")]
            self.assertEqual(1, len(calls))
            self.assertEqual(expected, calls[0]["json"]["transcript"])
            self.assertIn("First line\nwith exact second line", expected)
            self.assertTrue(expected.endswith("Reply with a unique tail"))
            self.assertEqual(expected_count, calls[0]["json"]["source_utterance_count"])
            uuid.UUID(calls[0]["headers"]["Idempotency-Key"])
            self.assertEqual(180.0, calls[0]["timeout"])
            self.assertEqual("Cloud summary", result.text)
            self.assertEqual(2, result.source_utterance_count)

    def test_summary_idempotency_key_covers_prompt_and_language(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            api = FakeCloudApi()
            service = self.service(api, temporary)
            utterances = [utterance(1, "The transcript is unchanged")]

            service.summarize(
                11,
                "Planning",
                utterances,
                language="en",
                prompt_version="prompt-v1",
            )
            service.summarize(
                11,
                "Planning",
                utterances,
                language="ru",
                prompt_version="prompt-v2",
            )
            service.summarize(
                11,
                "Planning",
                utterances,
                language="en",
                prompt_version="prompt-v1",
            )

            calls = [
                call for call in api.calls if call["path"].endswith("/summary-jobs")
            ]
            self.assertEqual(3, len(calls))
            self.assertNotEqual(
                calls[0]["headers"]["Idempotency-Key"],
                calls[1]["headers"]["Idempotency-Key"],
            )
            self.assertEqual(
                calls[0]["headers"]["Idempotency-Key"],
                calls[2]["headers"]["Idempotency-Key"],
            )

    def test_non_finite_processing_timeouts_use_bounded_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            api = FakeCloudApi()
            service = CloudProcessingService(
                api,  # type: ignore[arg-type]
                CloudDialogMappingStore(Path(temporary) / "cloud-map.json"),
                poll_interval_seconds=float("nan"),
                poll_timeout_seconds=float("inf"),
                summary_timeout_seconds=10_000,
            )

            self.assertEqual(1.0, service.poll_interval_seconds)
            self.assertEqual(300.0, service.poll_timeout_seconds)
            self.assertEqual(180.0, service.summary_timeout_seconds)

    def test_full_transcript_order_is_deterministic(self) -> None:
        later = utterance(2, "Second")
        earlier = utterance(1, "First")

        transcript, count = build_full_transcript([later, earlier])

        self.assertEqual(2, count)
        self.assertLess(transcript.index("First"), transcript.index("Second"))

    def test_quota_failure_is_typed_for_local_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            api = FakeCloudApi()
            api.failure = (
                ":complete-upload",
                FakeCloudApiError(
                    "MONTHLY_AUDIO_QUOTA_EXCEEDED",
                    "quota reached",
                    status_code=429,
                    details={"fallback": "local", "remaining": 0},
                ),
            )
            service = self.service(api, temporary)
            with self.assertRaises(CloudProcessingError) as caught:
                service.transcribe_audio(11, "Planning", audio_batch())
            error = caught.exception
            self.assertEqual(CloudFailureKind.QUOTA, error.kind)
            self.assertEqual(CloudFallbackAction.USE_LOCAL, error.fallback)
            self.assertTrue(error.should_offer_local_processing)
            self.assertFalse(error.retryable)
            self.assertNotIn("pcm", repr(error.details).lower())

    def test_server_fallback_metadata_is_honored_for_size_limit(self) -> None:
        error = CloudProcessingError.from_exception(
            FakeCloudApiError(
                "SUMMARY_TRANSCRIPT_TOO_LARGE",
                "too large",
                status_code=413,
                details={"fallback": "local"},
            )
        )
        self.assertEqual(CloudFailureKind.INVALID_REQUEST, error.kind)
        self.assertEqual(CloudFallbackAction.USE_LOCAL, error.fallback)
        self.assertTrue(error.should_offer_local_processing)

    def test_auth_and_unavailable_failures_have_distinct_actions(self) -> None:
        auth = CloudProcessingError.from_exception(
            FakeCloudApiError(
                "INVALID_ACCESS_TOKEN",
                "login required",
                status_code=401,
            )
        )
        unavailable = CloudProcessingError.from_exception(
            FakeCloudApiError(
                "SUMMARY_PROVIDER_UNAVAILABLE",
                "try later",
                status_code=503,
                retryable=True,
            )
        )
        self.assertEqual(CloudFailureKind.AUTH, auth.kind)
        self.assertTrue(auth.should_offer_authentication)
        self.assertEqual(CloudFailureKind.UNAVAILABLE, unavailable.kind)
        self.assertEqual(
            CloudFallbackAction.RETRY_REMOTE_OR_USE_LOCAL,
            unavailable.fallback,
        )
        self.assertTrue(unavailable.should_offer_local_processing)

    def test_oidc_refresh_failures_are_classified_as_auth(self) -> None:
        for code in ("AUTH_INVALID_GRANT", "AUTH_REQUIRED", "AUTH_NETWORK_ERROR"):
            with self.subTest(code=code):
                error = CloudProcessingError.from_exception(
                    FakeCloudApiError(code, "refresh failed", status_code=0)
                )
                self.assertEqual(CloudFailureKind.AUTH, error.kind)
                self.assertTrue(error.should_offer_authentication)
                self.assertTrue(error.should_offer_local_processing)

    def test_close_closes_underlying_client_once(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            api = FakeCloudApi()
            service = self.service(api, temporary)
            service.close()
            service.close()
            self.assertTrue(api.closed)
            with self.assertRaises(CloudProcessingError):
                service.ensure_cloud_dialog(1, "Closed")


class PcmConversionTest(unittest.TestCase):
    def test_invalid_partial_pcm_frame_is_rejected_before_upload(self) -> None:
        with self.assertRaises(CloudProcessingError) as caught:
            pcm16_to_wav(b"\x00", 16_000)
        self.assertEqual("INVALID_PCM_LENGTH", caught.exception.code)


if __name__ == "__main__":
    unittest.main()
