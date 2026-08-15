from __future__ import annotations

import hashlib
import io
import json
import math
import os
import tempfile
import threading
import time
import uuid
import wave
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any, Literal

from .cloud import CloudApiClient
from .config import data_dir
from .models import AudioBatch, SpeakerTurn, TranscriptionResult, Utterance

CloudAudio = AudioBatch | SpeakerTurn
CloudSessionKind = Literal["live", "media_file", "live_batch", "media_import"]

_MAPPING_SCHEMA_VERSION = 1
_MAPPING_FILENAME = "cloud-dialog-mapping.json"
_TERMINAL_SESSION_STATES = frozenset({"completed", "failed", "cancelled"})
_DEFAULT_POLL_INTERVAL_SECONDS = 1.0
_MAX_POLL_INTERVAL_SECONDS = 60.0
_DEFAULT_POLL_TIMEOUT_SECONDS = 300.0
_MAX_POLL_TIMEOUT_SECONDS = 3_600.0
_DEFAULT_SUMMARY_TIMEOUT_SECONDS = 180.0
_MAX_SUMMARY_TIMEOUT_SECONDS = 900.0


class CloudFailureKind(str, Enum):
    """Stable failure categories consumed by desktop UI/fallback policy."""

    AUTH = "auth"
    QUOTA = "quota"
    UNAVAILABLE = "unavailable"
    INVALID_REQUEST = "invalid_request"
    LOCAL_STATE = "local_state"
    CANCELLED = "cancelled"


class CloudFallbackAction(str, Enum):
    NONE = "none"
    AUTHENTICATE = "authenticate"
    USE_LOCAL = "use_local"
    RETRY_REMOTE_OR_USE_LOCAL = "retry_remote_or_use_local"


class CloudProcessingError(RuntimeError):
    """A cloud failure with a UI-safe fallback classification.

    Audio and transcript contents are intentionally never included in this
    exception. ``details`` is restricted to server metadata and counters.
    """

    def __init__(
        self,
        kind: CloudFailureKind,
        code: str,
        message: str,
        *,
        status_code: int | None = None,
        details: Mapping[str, Any] | None = None,
        retryable: bool = False,
        fallback: CloudFallbackAction | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.code = str(code or "CLOUD_PROCESSING_ERROR")
        self.message = str(message or "Cloud processing failed")
        self.status_code = status_code
        self.details = dict(details or {})
        self.retryable = bool(retryable)
        self.fallback = fallback or _default_fallback(kind, self.retryable)

    @property
    def should_offer_authentication(self) -> bool:
        return self.fallback is CloudFallbackAction.AUTHENTICATE

    @property
    def should_offer_local_processing(self) -> bool:
        return self.kind in {
            CloudFailureKind.AUTH,
            CloudFailureKind.QUOTA,
            CloudFailureKind.UNAVAILABLE,
            CloudFailureKind.CANCELLED,
        } or self.fallback in {
            CloudFallbackAction.USE_LOCAL,
            CloudFallbackAction.RETRY_REMOTE_OR_USE_LOCAL,
        }

    @classmethod
    def from_exception(cls, error: BaseException) -> "CloudProcessingError":
        if isinstance(error, cls):
            return error
        code = str(getattr(error, "code", "CLOUD_REQUEST_FAILED") or "CLOUD_REQUEST_FAILED")
        raw_status = getattr(error, "status_code", None)
        status_code = raw_status if isinstance(raw_status, int) else None
        raw_details = getattr(error, "details", None)
        details = dict(raw_details) if isinstance(raw_details, Mapping) else {}
        message = str(getattr(error, "message", "") or str(error) or "Cloud request failed")
        kind = classify_cloud_failure(code, status_code)
        retryable = bool(getattr(error, "retryable", False))
        if kind is CloudFailureKind.UNAVAILABLE:
            retryable = True
        fallback = _fallback_from_details(details)
        return cls(
            kind,
            code,
            message,
            status_code=status_code,
            details=details,
            retryable=retryable,
            fallback=fallback,
        )


def classify_cloud_failure(
    code: str | None,
    status_code: int | None = None,
) -> CloudFailureKind:
    normalized = str(code or "").strip().upper()
    if status_code in {401, 403} or normalized.startswith("AUTH_") or normalized in {
        "AUTHENTICATION_REQUIRED",
        "INVALID_ACCESS_TOKEN",
        "ACCESS_TOKEN_EXPIRED",
        "TOKEN_EXPIRED",
        "UNAUTHORIZED",
        "FORBIDDEN",
    }:
        return CloudFailureKind.AUTH
    if (
        status_code == 402
        or "QUOTA" in normalized
        or normalized
        in {
            "ENTITLEMENT_REQUIRED",
            "INSUFFICIENT_CREDITS",
            "INSUFFICIENT_TOKENS",
            "TOKENS_EXHAUSTED",
        }
    ):
        return CloudFailureKind.QUOTA
    if normalized in {"SESSION_CANCELLED", "CANCELLED"}:
        return CloudFailureKind.CANCELLED
    if (
        status_code in {408, 425, 429}
        or (status_code is not None and status_code >= 500)
        or normalized
        in {
            "CLOUD_NETWORK_ERROR",
            "CLOUD_UPLOAD_NETWORK_ERROR",
            "REMOTE_PROCESSING_TIMEOUT",
            "SUMMARY_PROVIDER_UNAVAILABLE",
            "SUMMARY_PROVIDER_INVALID_RESPONSE",
            "NO_HEALTHY_PROVIDER",
            "PROVIDER_NOT_CONFIGURED",
            "INVALID_CLOUD_RESPONSE",
        }
    ):
        return CloudFailureKind.UNAVAILABLE
    return CloudFailureKind.INVALID_REQUEST


def _default_fallback(
    kind: CloudFailureKind,
    retryable: bool,
) -> CloudFallbackAction:
    if kind is CloudFailureKind.AUTH:
        return CloudFallbackAction.AUTHENTICATE
    if kind in {CloudFailureKind.QUOTA, CloudFailureKind.CANCELLED}:
        return CloudFallbackAction.USE_LOCAL
    if kind is CloudFailureKind.UNAVAILABLE:
        return (
            CloudFallbackAction.RETRY_REMOTE_OR_USE_LOCAL
            if retryable
            else CloudFallbackAction.USE_LOCAL
        )
    return CloudFallbackAction.NONE


def _fallback_from_details(details: Mapping[str, Any]) -> CloudFallbackAction | None:
    value = str(details.get("fallback") or "").strip().casefold()
    if value in {"local", "use_local", "local_processing"}:
        return CloudFallbackAction.USE_LOCAL
    if value in {"authenticate", "login", "reauthenticate"}:
        return CloudFallbackAction.AUTHENTICATE
    if value in {"retry", "retry_or_local", "retry_remote_or_use_local"}:
        return CloudFallbackAction.RETRY_REMOTE_OR_USE_LOCAL
    return None


@dataclass(frozen=True)
class CloudDialogMapping:
    local_dialog_id: int
    cloud_dialog_id: str
    confirmed: bool
    title: str
    started_at: str


class CloudDialogMappingStore:
    """Small account-scoped dialog map stored atomically outside SQLite."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else data_dir() / _MAPPING_FILENAME
        self._lock = threading.RLock()

    def get(self, account_key: str, local_dialog_id: int) -> str | None:
        with self._lock:
            record = self._record(self._read(), account_key, local_dialog_id)
            return record.cloud_dialog_id if record is not None and record.confirmed else None

    def reserve(
        self,
        account_key: str,
        local_dialog_id: int,
        *,
        title: str,
        started_at: str,
    ) -> CloudDialogMapping:
        local_id = _local_dialog_id(local_dialog_id)
        normalized_title = _dialog_title(title, local_id)
        normalized_started_at = _iso_timestamp(started_at)
        with self._lock:
            document = self._read()
            existing = self._record(document, account_key, local_id)
            if existing is not None:
                return existing
            account = self._account(document, account_key, create=True)
            cloud_id = str(uuid.uuid4())
            account[str(local_id)] = {
                "cloud_dialog_id": cloud_id,
                "confirmed": False,
                "title": normalized_title,
                "started_at": normalized_started_at,
            }
            self._write(document)
            return CloudDialogMapping(
                local_dialog_id=local_id,
                cloud_dialog_id=cloud_id,
                confirmed=False,
                title=normalized_title,
                started_at=normalized_started_at,
            )

    def confirm(
        self,
        account_key: str,
        local_dialog_id: int,
        cloud_dialog_id: str,
    ) -> CloudDialogMapping:
        local_id = _local_dialog_id(local_dialog_id)
        normalized_cloud_id = _uuid_string(cloud_dialog_id, "cloud dialog ID")
        with self._lock:
            document = self._read()
            account = self._account(document, account_key, create=False)
            raw = account.get(str(local_id))
            if not isinstance(raw, dict):
                raise _mapping_error("The reserved cloud dialog mapping is missing")
            if raw.get("cloud_dialog_id") != normalized_cloud_id:
                raise _mapping_error("The cloud dialog mapping changed unexpectedly")
            raw["confirmed"] = True
            self._write(document)
            record = self._record(document, account_key, local_id)
            if record is None:
                raise _mapping_error("The cloud dialog mapping could not be confirmed")
            return record

    def _read(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"schema_version": _MAPPING_SCHEMA_VERSION, "accounts": {}}
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise _mapping_error("The cloud dialog mapping file cannot be read", error) from error
        if not isinstance(payload, dict):
            raise _mapping_error("The cloud dialog mapping file has an invalid format")
        if payload.get("schema_version") != _MAPPING_SCHEMA_VERSION:
            raise _mapping_error("The cloud dialog mapping schema is not supported")
        if not isinstance(payload.get("accounts"), dict):
            raise _mapping_error("The cloud dialog mapping accounts section is invalid")
        return payload

    def _write(self, document: Mapping[str, Any]) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                dir=self.path.parent,
            )
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    json.dump(document, stream, ensure_ascii=False, indent=2, sort_keys=True)
                    stream.write("\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                try:
                    os.chmod(temporary_name, 0o600)
                except OSError:
                    pass
                os.replace(temporary_name, self.path)
                _fsync_directory(self.path.parent)
            except BaseException:
                try:
                    os.unlink(temporary_name)
                except OSError:
                    pass
                raise
        except CloudProcessingError:
            raise
        except OSError as error:
            raise _mapping_error("The cloud dialog mapping file cannot be saved", error) from error

    @staticmethod
    def _account_hash(account_key: str) -> str:
        normalized = str(account_key or "").strip()
        if not normalized:
            raise _mapping_error("The cloud account key cannot be empty")
        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()

    def _account(
        self,
        document: dict[str, Any],
        account_key: str,
        *,
        create: bool,
    ) -> dict[str, Any]:
        accounts = document.get("accounts")
        if not isinstance(accounts, dict):
            raise _mapping_error("The cloud dialog mapping accounts section is invalid")
        key = self._account_hash(account_key)
        account = accounts.get(key)
        if account is None and create:
            account = {}
            accounts[key] = account
        if account is None:
            return {}
        if not isinstance(account, dict):
            raise _mapping_error("The cloud dialog account mapping is invalid")
        return account

    def _record(
        self,
        document: dict[str, Any],
        account_key: str,
        local_dialog_id: int,
    ) -> CloudDialogMapping | None:
        account = self._account(document, account_key, create=False)
        raw = account.get(str(_local_dialog_id(local_dialog_id)))
        if raw is None:
            return None
        if not isinstance(raw, dict):
            raise _mapping_error("A cloud dialog mapping entry is invalid")
        try:
            cloud_id = _uuid_string(raw.get("cloud_dialog_id"), "cloud dialog ID")
            confirmed = raw.get("confirmed") is True
            title = str(raw["title"])
            started_at = _iso_timestamp(raw["started_at"])
        except (KeyError, TypeError, ValueError, CloudProcessingError) as error:
            raise _mapping_error("A cloud dialog mapping entry is invalid", error) from error
        return CloudDialogMapping(
            local_dialog_id=_local_dialog_id(local_dialog_id),
            cloud_dialog_id=cloud_id,
            confirmed=confirmed,
            title=title,
            started_at=started_at,
        )


@dataclass(frozen=True)
class CloudUploadedChunk:
    session_id: str
    chunk_id: str
    sequence_no: int
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class CloudSummary:
    text: str
    model: str
    model_label: str
    prompt_version: str
    source_utterance_count: int
    id: str | None = None
    dialog_id: str | None = None
    completed_at: float | None = None


@dataclass(frozen=True)
class _UploadedAudio:
    sequence_no: int
    audio: CloudAudio


class CloudTranscriptionSession:
    """One remote job with a sequence shared by every input device/source."""

    def __init__(
        self,
        service: "CloudProcessingService",
        *,
        session_id: str,
        cloud_dialog_id: str,
        kind: Literal["live", "media_file"],
        poll_interval_seconds: float,
        poll_timeout_seconds: float,
    ) -> None:
        self._service = service
        self.session_id = _uuid_string(session_id, "transcription session ID")
        self.cloud_dialog_id = _uuid_string(cloud_dialog_id, "cloud dialog ID")
        self.kind = kind
        self._poll_interval_seconds = _bounded_seconds(
            poll_interval_seconds,
            default=_DEFAULT_POLL_INTERVAL_SECONDS,
            minimum=0.0,
            maximum=_MAX_POLL_INTERVAL_SECONDS,
        )
        self._poll_timeout_seconds = _bounded_seconds(
            poll_timeout_seconds,
            default=_DEFAULT_POLL_TIMEOUT_SECONDS,
            minimum=0.001,
            maximum=_MAX_POLL_TIMEOUT_SECONDS,
        )
        self._lock = threading.RLock()
        self._next_sequence = 0
        self._used_sequences: set[int] = set()
        self._uploaded: dict[int, _UploadedAudio] = {}
        self._closed = False
        self._result: list[TranscriptionResult] | None = None

    @property
    def next_sequence_no(self) -> int:
        with self._lock:
            return self._next_sequence

    @property
    def uploaded_sequences(self) -> tuple[int, ...]:
        with self._lock:
            return tuple(sorted(self._uploaded))

    def submit_audio(
        self,
        audio: CloudAudio,
        *,
        sequence_no: int | None = None,
    ) -> CloudUploadedChunk:
        if not isinstance(audio, (AudioBatch, SpeakerTurn)):
            raise TypeError("audio must be AudioBatch or SpeakerTurn")
        with self._lock:
            if self._closed:
                raise CloudProcessingError(
                    CloudFailureKind.INVALID_REQUEST,
                    "SESSION_NOT_ACCEPTING_CHUNKS",
                    "The cloud transcription session is already closed",
                )
            sequence = self._reserve_sequence(sequence_no)
            try:
                wav_bytes = pcm16_to_wav(audio.pcm_bytes, audio.sample_rate)
                digest = hashlib.sha256(wav_bytes).hexdigest()
                # A stable ID makes prepare/upload/complete safe to retry after
                # an ambiguous network failure without creating another chunk.
                chunk_id = str(
                    uuid.uuid5(
                        uuid.UUID(self.session_id),
                        f"pretty-listener:audio-chunk:{sequence}",
                    )
                )
                prepared = self._service._request(
                    "POST",
                    f"/v1/transcription/sessions/{self.session_id}/chunks:prepare",
                    json={
                        "id": chunk_id,
                        "sequence_no": sequence,
                        "source": audio.source,
                        "device_name": audio.device_name,
                        "audio_started_at": _epoch_iso(audio.started_at),
                        "audio_ended_at": _epoch_iso(audio.ended_at),
                        "local_cluster_id": audio.local_cluster_id,
                        "codec": "wav",
                        "content_type": "audio/wav",
                        "sample_rate": int(audio.sample_rate),
                        "channels": 1,
                        "expected_size_bytes": len(wav_bytes),
                    },
                )
                prepared_body = _response_object(prepared, "prepare audio chunk")
                chunk = _object_field(prepared_body, "chunk", "prepare audio chunk")
                returned_chunk_id = _uuid_string(chunk.get("id"), "audio chunk ID")
                if returned_chunk_id != chunk_id:
                    raise _invalid_response("The cloud returned an unexpected audio chunk ID")
                upload_url = _string_field(prepared_body, "upload_url", "prepare audio chunk")
                upload_headers = _string_mapping(prepared_body.get("headers"), "upload headers")
                self._service._upload(upload_url, wav_bytes, upload_headers)
            except CloudProcessingError as error:
                # If complete-upload committed but its response was lost, the
                # backend deliberately refuses to mint another upload URL.
                # Replaying the idempotent confirmation with the deterministic
                # chunk ID and digest lets the client converge without
                # overwriting audio that a worker may already be reading.
                if error.code != "CHUNK_UPLOAD_ALREADY_COMPLETED":
                    self._release_failed_sequence(sequence, sequence_no)
                    raise
            except Exception:
                self._release_failed_sequence(sequence, sequence_no)
                raise
            try:
                self._service._request(
                    "POST",
                    (
                        f"/v1/transcription/sessions/{self.session_id}/chunks/"
                        f"{chunk_id}:complete-upload"
                    ),
                    json={"sha256": digest, "size_bytes": len(wav_bytes)},
                )
            except Exception:
                self._release_failed_sequence(sequence, sequence_no)
                raise
            self._uploaded[sequence] = _UploadedAudio(sequence, audio)
            return CloudUploadedChunk(
                session_id=self.session_id,
                chunk_id=chunk_id,
                sequence_no=sequence,
                sha256=digest,
                size_bytes=len(wav_bytes),
            )

    def _release_failed_sequence(
        self,
        sequence: int,
        requested_sequence: int | None,
    ) -> None:
        self._used_sequences.discard(sequence)
        # submit_audio holds the session lock for the whole operation, so an
        # automatically allocated sequence can safely be reused by the next
        # retry. Explicit sparse sequence numbers still keep the monotonic
        # allocation cursor that the caller requested.
        if requested_sequence is None and self._next_sequence == sequence + 1:
            self._next_sequence = sequence

    def finish(self, *, timeout_seconds: float | None = None) -> list[TranscriptionResult]:
        with self._lock:
            if self._result is not None:
                return list(self._result)
            self._closed = True
            initial = self._service._request(
                "POST",
                f"/v1/transcription/sessions/{self.session_id}:finish",
            )
            status = self._wait_until_terminal(
                _response_object(initial, "finish transcription session"),
                timeout_seconds=timeout_seconds,
            )
            state = str(status.get("state") or "").casefold()
            if state == "cancelled":
                raise CloudProcessingError(
                    CloudFailureKind.CANCELLED,
                    "SESSION_CANCELLED",
                    "The cloud transcription session was cancelled",
                    details={"session_id": self.session_id},
                )
            failed_chunks = _nonnegative_int(status.get("failed_chunks"), default=0)
            if state == "failed" or failed_chunks:
                raise CloudProcessingError(
                    CloudFailureKind.UNAVAILABLE,
                    "REMOTE_TRANSCRIPTION_FAILED",
                    "Cloud transcription could not process all audio chunks",
                    details={
                        "session_id": self.session_id,
                        "accepted_chunks": _nonnegative_int(
                            status.get("accepted_chunks"), default=len(self._uploaded)
                        ),
                        "completed_chunks": _nonnegative_int(
                            status.get("completed_chunks"), default=0
                        ),
                        "failed_chunks": failed_chunks,
                        "empty_chunks": _nonnegative_int(
                            status.get("empty_chunks"), default=0
                        ),
                    },
                    retryable=True,
                )
            response = self._service._request(
                "GET",
                f"/v1/transcription/sessions/{self.session_id}/results",
            )
            body = _response_object(response, "get transcription results")
            raw_items = body.get("items")
            if not isinstance(raw_items, list):
                raise _invalid_response("Cloud transcription results do not contain an item list")
            by_sequence: dict[int, Mapping[str, Any]] = {}
            for raw_item in raw_items:
                if not isinstance(raw_item, Mapping):
                    raise _invalid_response("A cloud transcription result is malformed")
                sequence = _nonnegative_int(raw_item.get("sequence_no"), default=-1)
                if sequence < 0 or sequence in by_sequence:
                    raise _invalid_response("Cloud transcription result sequences are invalid")
                by_sequence[sequence] = raw_item
            unknown_sequences = set(by_sequence).difference(self._uploaded)
            if unknown_sequences:
                raise _invalid_response("Cloud transcription returned an unknown sequence")
            result = [
                _transcription_result(by_sequence.get(sequence), uploaded.audio)
                for sequence, uploaded in sorted(self._uploaded.items())
            ]
            self._result = result
            return list(result)

    def cancel(self) -> None:
        with self._lock:
            if self._result is not None:
                return
            self._closed = True
            self._service._request(
                "POST",
                f"/v1/transcription/sessions/{self.session_id}:cancel",
            )

    def cancel_best_effort(self) -> None:
        try:
            self.cancel()
        except Exception:
            pass

    def _reserve_sequence(self, sequence_no: int | None) -> int:
        if sequence_no is None:
            sequence = self._next_sequence
            while sequence in self._used_sequences:
                sequence += 1
        else:
            if isinstance(sequence_no, bool):
                raise ValueError("sequence_no must be a non-negative integer")
            sequence = int(sequence_no)
            if sequence < 0:
                raise ValueError("sequence_no must be a non-negative integer")
        if sequence in self._used_sequences:
            raise CloudProcessingError(
                CloudFailureKind.INVALID_REQUEST,
                "CHUNK_SEQUENCE_CONFLICT",
                f"Sequence {sequence} is already used in this cloud session",
            )
        self._used_sequences.add(sequence)
        self._next_sequence = max(self._next_sequence, sequence + 1)
        return sequence

    def _wait_until_terminal(
        self,
        status: dict[str, Any],
        *,
        timeout_seconds: float | None,
    ) -> dict[str, Any]:
        timeout = _bounded_seconds(
            timeout_seconds,
            default=self._poll_timeout_seconds,
            minimum=0.001,
            maximum=_MAX_POLL_TIMEOUT_SECONDS,
        )
        deadline = self._service._monotonic() + timeout
        while str(status.get("state") or "").casefold() not in _TERMINAL_SESSION_STATES:
            if self._service._monotonic() >= deadline:
                raise CloudProcessingError(
                    CloudFailureKind.UNAVAILABLE,
                    "REMOTE_PROCESSING_TIMEOUT",
                    "Cloud transcription did not finish in time",
                    details={"session_id": self.session_id},
                    retryable=True,
                )
            self._service._sleep(self._poll_interval_seconds)
            response = self._service._request(
                "GET",
                f"/v1/transcription/sessions/{self.session_id}",
            )
            status = _response_object(response, "poll transcription session")
        return status


class CloudProcessingService:
    """Synchronous cloud pipeline intended for desktop worker executors."""

    def __init__(
        self,
        api: CloudApiClient,
        mapping_store: CloudDialogMappingStore | None = None,
        *,
        account_key: str = "default",
        poll_interval_seconds: float = 1.0,
        poll_timeout_seconds: float = 300.0,
        summary_timeout_seconds: float | None = None,
        sleep: Any = time.sleep,
        monotonic: Any = time.monotonic,
    ) -> None:
        self.api = api
        self.mapping_store = mapping_store or CloudDialogMappingStore()
        self.account_key = str(account_key or "").strip()
        if not self.account_key:
            raise ValueError("account_key cannot be empty")
        self.poll_interval_seconds = _bounded_seconds(
            poll_interval_seconds,
            default=_DEFAULT_POLL_INTERVAL_SECONDS,
            minimum=0.0,
            maximum=_MAX_POLL_INTERVAL_SECONDS,
        )
        self.poll_timeout_seconds = _bounded_seconds(
            poll_timeout_seconds,
            default=_DEFAULT_POLL_TIMEOUT_SECONDS,
            minimum=0.001,
            maximum=_MAX_POLL_TIMEOUT_SECONDS,
        )
        configured_summary_timeout = getattr(
            getattr(api, "config", None),
            "summary_timeout_seconds",
            _DEFAULT_SUMMARY_TIMEOUT_SECONDS,
        )
        self.summary_timeout_seconds = _bounded_seconds(
            (
                configured_summary_timeout
                if summary_timeout_seconds is None
                else summary_timeout_seconds
            ),
            default=_DEFAULT_SUMMARY_TIMEOUT_SECONDS,
            minimum=0.001,
            maximum=_MAX_SUMMARY_TIMEOUT_SECONDS,
        )
        self._sleep = sleep
        self._monotonic = monotonic
        self._dialog_lock = threading.RLock()
        self._state_lock = threading.RLock()
        self._closed = False

    def ensure_cloud_dialog(
        self,
        local_dialog_id: int,
        dialog_title: str,
        *,
        started_at: float | datetime | None = None,
    ) -> str:
        self._require_open()
        local_id = _local_dialog_id(local_dialog_id)
        timestamp = _datetime_iso(started_at)
        with self._dialog_lock:
            record = self.mapping_store.reserve(
                self.account_key,
                local_id,
                title=dialog_title,
                started_at=timestamp,
            )
            if record.confirmed:
                return record.cloud_dialog_id
            response = self._request(
                "POST",
                "/v1/dialogs",
                json={
                    "id": record.cloud_dialog_id,
                    "title": record.title,
                    "started_at": record.started_at,
                },
            )
            body = _response_object(response, "create cloud dialog")
            returned_id = _uuid_string(body.get("id"), "cloud dialog ID")
            if returned_id != record.cloud_dialog_id:
                raise _invalid_response("The cloud returned an unexpected dialog ID")
            return self.mapping_store.confirm(
                self.account_key,
                local_id,
                record.cloud_dialog_id,
            ).cloud_dialog_id

    def start_transcription(
        self,
        local_dialog_id: int,
        dialog_title: str,
        *,
        kind: CloudSessionKind = "live",
        language: str | None = None,
        started_at: float | datetime | None = None,
    ) -> CloudTranscriptionSession:
        self._require_open()
        normalized_kind = _session_kind(kind)
        cloud_dialog_id = self.ensure_cloud_dialog(
            local_dialog_id,
            dialog_title,
            started_at=started_at,
        )
        payload: dict[str, Any] = {
            "dialog_id": cloud_dialog_id,
            "kind": normalized_kind,
            "task_type": "transcription",
        }
        if language:
            payload["language"] = str(language).strip()
        response = self._request("POST", "/v1/transcription/sessions", json=payload)
        body = _response_object(response, "create transcription session")
        session_id = _uuid_string(body.get("id"), "transcription session ID")
        return CloudTranscriptionSession(
            self,
            session_id=session_id,
            cloud_dialog_id=cloud_dialog_id,
            kind=normalized_kind,
            poll_interval_seconds=self.poll_interval_seconds,
            poll_timeout_seconds=self.poll_timeout_seconds,
        )

    def transcribe_audio(
        self,
        local_dialog_id: int,
        dialog_title: str,
        audio: CloudAudio,
        kind: CloudSessionKind = "live",
        sequence_no: int | None = None,
        *,
        language: str | None = None,
    ) -> TranscriptionResult:
        session = self.start_transcription(
            local_dialog_id,
            dialog_title,
            kind=kind,
            language=language,
            started_at=audio.started_at,
        )
        try:
            session.submit_audio(audio, sequence_no=sequence_no)
            results = session.finish()
        except Exception:
            session.cancel_best_effort()
            raise
        if len(results) != 1:
            raise _invalid_response("A single audio chunk returned multiple results")
        return results[0]

    def summarize(
        self,
        local_dialog_id: int,
        dialog_title: str,
        utterances: Iterable[Utterance],
        *,
        language: str | None = None,
        model_label: str | None = None,
        prompt_version: str | None = None,
    ) -> CloudSummary:
        self._require_open()
        items = list(utterances)
        transcript, source_count = build_full_transcript(items)
        if not transcript.strip():
            raise CloudProcessingError(
                CloudFailureKind.INVALID_REQUEST,
                "EMPTY_TRANSCRIPT",
                "A non-empty transcript is required for cloud summary",
            )
        started_at = min(
            (item.started_at for item in items if math.isfinite(item.started_at)),
            default=time.time(),
        )
        cloud_dialog_id = self.ensure_cloud_dialog(
            local_dialog_id,
            dialog_title,
            started_at=started_at,
        )
        payload: dict[str, Any] = {
            "transcript": transcript,
            "source_utterance_count": source_count,
        }
        if language:
            payload["language"] = str(language).strip()
        if model_label:
            payload["model_label"] = str(model_label).strip()
        if prompt_version:
            payload["prompt_version"] = str(prompt_version).strip()
        # The backend binds an idempotency key to the complete request body.
        # Include generation metadata as well as the transcript so that a new
        # prompt/model/language can legitimately create a new summary for an
        # unchanged dialog instead of receiving IDEMPOTENCY_KEY_REUSED.
        request_fingerprint = hashlib.sha256(
            json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        idempotency_key = str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                (
                    f"pretty-listener:summary:{self.account_key}:"
                    f"{cloud_dialog_id}:{request_fingerprint}"
                ),
            )
        )
        response = self._request(
            "POST",
            f"/v1/dialogs/{cloud_dialog_id}/summary-jobs",
            json=payload,
            headers={"Idempotency-Key": idempotency_key},
            timeout=self.summary_timeout_seconds,
        )
        body = _response_object(response, "create cloud summary")
        text = _string_field(body, "text", "create cloud summary")
        if not text.strip():
            raise _invalid_response("The cloud returned an empty summary")
        returned_count = _nonnegative_int(
            body.get("source_utterance_count"),
            default=source_count,
        )
        return CloudSummary(
            text=text,
            model=str(body.get("model") or "cloud"),
            model_label=str(body.get("model_label") or model_label or "Cloud"),
            prompt_version=str(body.get("prompt_version") or prompt_version or "cloud"),
            source_utterance_count=returned_count,
            id=_optional_uuid_string(body.get("id"), "summary ID"),
            dialog_id=_optional_uuid_string(body.get("dialog_id"), "summary dialog ID"),
            completed_at=_optional_timestamp(body.get("completed_at")),
        )

    def close(self) -> None:
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            close = getattr(self.api, "close", None)
            if callable(close):
                close()

    def _require_open(self) -> None:
        with self._state_lock:
            if self._closed:
                raise CloudProcessingError(
                    CloudFailureKind.INVALID_REQUEST,
                    "CLOUD_SERVICE_CLOSED",
                    "The cloud processing service is closed",
                )

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: object | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> object:
        self._require_open()
        try:
            return self.api.request(
                method,
                path,
                json=json,
                headers=headers,
                timeout=timeout,
            )
        except Exception as error:
            raise CloudProcessingError.from_exception(error) from error

    def _upload(
        self,
        url: str,
        data: bytes,
        headers: Mapping[str, str],
    ) -> None:
        self._require_open()
        try:
            self.api.upload(url, data, headers=headers)
        except Exception as error:
            raise CloudProcessingError.from_exception(error) from error

    def __enter__(self) -> "CloudProcessingService":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


def pcm16_to_wav(pcm_bytes: bytes, sample_rate: int, *, channels: int = 1) -> bytes:
    """Wrap signed little-endian PCM16 in an in-memory WAV container."""

    pcm = bytes(pcm_bytes)
    rate = int(sample_rate)
    channel_count = int(channels)
    if not pcm:
        raise CloudProcessingError(
            CloudFailureKind.INVALID_REQUEST,
            "EMPTY_AUDIO",
            "An audio batch cannot be empty",
        )
    if not 8_000 <= rate <= 192_000:
        raise CloudProcessingError(
            CloudFailureKind.INVALID_REQUEST,
            "INVALID_SAMPLE_RATE",
            "The audio sample rate is outside the supported range",
        )
    if channel_count not in {1, 2}:
        raise CloudProcessingError(
            CloudFailureKind.INVALID_REQUEST,
            "INVALID_CHANNEL_COUNT",
            "Only mono and stereo audio are supported",
        )
    frame_width = 2 * channel_count
    if len(pcm) % frame_width:
        raise CloudProcessingError(
            CloudFailureKind.INVALID_REQUEST,
            "INVALID_PCM_LENGTH",
            "PCM16 audio must contain complete sample frames",
        )
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(channel_count)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(pcm)
    return output.getvalue()


def build_full_transcript(utterances: Iterable[Utterance]) -> tuple[str, int]:
    """Build one lossless text payload; no chunking or length truncation."""

    blocks: list[str] = []
    ordered = sorted(
        utterances,
        key=lambda item: (
            float(item.started_at),
            float(item.ended_at),
            int(item.id),
        ),
    )
    for utterance in ordered:
        if not utterance.text.strip():
            continue
        speaker = "Я"
        if utterance.source == "remote":
            speaker = (utterance.speaker_display_name or "Собеседник").strip()
        timestamp = _epoch_iso(utterance.started_at)
        blocks.append(f"[{timestamp} | {speaker}]\n{utterance.text}")
    return "\n\n".join(blocks), len(blocks)


def _transcription_result(
    raw: Mapping[str, Any] | None,
    audio: CloudAudio,
) -> TranscriptionResult:
    if raw is None:
        return TranscriptionResult(
            source=audio.source,
            started_at=audio.started_at,
            ended_at=audio.ended_at,
            recognized_at=time.time(),
            language=None,
            language_probability=None,
            text="",
            device_name=audio.device_name,
            speaker_voiceprint=audio.speaker_voiceprint,
            clustering_voiceprint=getattr(audio, "clustering_voiceprint", None),
            local_cluster_id=audio.local_cluster_id,
        )
    source = str(raw.get("source") or audio.source)
    if source not in {"self", "remote"}:
        raise _invalid_response("Cloud transcription returned an invalid source")
    return TranscriptionResult(
        source=source,  # type: ignore[arg-type]
        started_at=_timestamp(raw.get("started_at"), audio.started_at),
        ended_at=_timestamp(raw.get("ended_at"), audio.ended_at),
        recognized_at=_timestamp(raw.get("recognized_at"), time.time()),
        language=_optional_string(raw.get("language")),
        language_probability=_optional_probability(raw.get("language_probability")),
        text=str(raw.get("text") or ""),
        device_name=_optional_string(raw.get("device_name")) or audio.device_name,
        speaker_voiceprint=audio.speaker_voiceprint,
        clustering_voiceprint=getattr(audio, "clustering_voiceprint", None),
        local_cluster_id=audio.local_cluster_id,
    )


def _mapping_error(message: str, error: BaseException | None = None) -> CloudProcessingError:
    details = {"error_class": type(error).__name__} if error is not None else None
    return CloudProcessingError(
        CloudFailureKind.LOCAL_STATE,
        "CLOUD_DIALOG_MAPPING_ERROR",
        message,
        details=details,
    )


def _invalid_response(message: str) -> CloudProcessingError:
    return CloudProcessingError(
        CloudFailureKind.UNAVAILABLE,
        "INVALID_CLOUD_RESPONSE",
        message,
        retryable=True,
    )


def _response_object(value: object, operation: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _invalid_response(f"Cloud response for {operation} is not an object")
    return value


def _object_field(value: Mapping[str, Any], key: str, operation: str) -> dict[str, Any]:
    field = value.get(key)
    if not isinstance(field, dict):
        raise _invalid_response(f"Cloud response for {operation} has no valid {key}")
    return field


def _string_field(value: Mapping[str, Any], key: str, operation: str) -> str:
    field = value.get(key)
    if not isinstance(field, str) or not field.strip():
        raise _invalid_response(f"Cloud response for {operation} has no valid {key}")
    return field


def _string_mapping(value: object, label: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise _invalid_response(f"Cloud response contains invalid {label}")
    result: dict[str, str] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not isinstance(item, str):
            raise _invalid_response(f"Cloud response contains invalid {label}")
        result[key] = item
    return result


def _session_kind(kind: CloudSessionKind | str) -> Literal["live", "media_file"]:
    normalized = str(kind or "").strip().casefold()
    aliases = {
        "live": "live",
        "live_batch": "live",
        "media_file": "media_file",
        "media_import": "media_file",
    }
    try:
        return aliases[normalized]  # type: ignore[return-value]
    except KeyError as error:
        raise ValueError(f"Unsupported cloud transcription kind: {kind!r}") from error


def _local_dialog_id(value: int) -> int:
    if isinstance(value, bool):
        raise ValueError("local_dialog_id must be a positive integer")
    local_id = int(value)
    if local_id < 1:
        raise ValueError("local_dialog_id must be a positive integer")
    return local_id


def _dialog_title(value: str, local_dialog_id: int) -> str:
    title = str(value or "").strip() or f"Dialog {local_dialog_id}"
    return title[:500]


def _uuid_string(value: object, label: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as error:
        raise _invalid_response(f"Cloud response contains an invalid {label}") from error


def _optional_uuid_string(value: object, label: str) -> str | None:
    if value is None:
        return None
    return _uuid_string(value, label)


def _nonnegative_int(value: object, *, default: int) -> int:
    try:
        result = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return default
    return result if result >= 0 else default


def _bounded_seconds(
    value: object,
    *,
    default: float,
    minimum: float,
    maximum: float,
) -> float:
    if value is None:
        return default
    try:
        result = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(result) or result < minimum or result > maximum:
        return default
    return result


def _optional_string(value: object) -> str | None:
    if value is None:
        return None
    result = str(value).strip()
    return result or None


def _optional_probability(value: object) -> float | None:
    if value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) and 0.0 <= result <= 1.0 else None


def _epoch_iso(value: float) -> str:
    if not math.isfinite(float(value)):
        raise ValueError("Timestamp must be finite")
    return datetime.fromtimestamp(float(value), tz=UTC).isoformat().replace("+00:00", "Z")


def _datetime_iso(value: float | datetime | None) -> str:
    if value is None:
        parsed = datetime.now(tz=UTC)
    elif isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            parsed = value.replace(tzinfo=UTC)
        else:
            parsed = value.astimezone(UTC)
    else:
        return _epoch_iso(float(value))
    return parsed.isoformat().replace("+00:00", "Z")


def _iso_timestamp(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Timestamp must be a string")
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("Timestamp must include a UTC offset")
    return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _timestamp(value: object, default: float) -> float:
    if value is None:
        return float(default)
    if isinstance(value, (int, float)):
        result = float(value)
    elif isinstance(value, str):
        try:
            result = datetime.fromisoformat(value.strip().replace("Z", "+00:00")).timestamp()
        except ValueError:
            return float(default)
    else:
        return float(default)
    return result if math.isfinite(result) else float(default)


def _optional_timestamp(value: object) -> float | None:
    if value is None:
        return None
    result = _timestamp(value, float("nan"))
    return result if math.isfinite(result) else None


def _fsync_directory(path: Path) -> None:
    flags = getattr(os, "O_DIRECTORY", 0) | os.O_RDONLY
    try:
        descriptor = os.open(path, flags)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


__all__ = [
    "CloudDialogMapping",
    "CloudDialogMappingStore",
    "CloudFailureKind",
    "CloudFallbackAction",
    "CloudProcessingError",
    "CloudProcessingService",
    "CloudSummary",
    "CloudTranscriptionSession",
    "CloudUploadedChunk",
    "build_full_transcript",
    "classify_cloud_failure",
    "pcm16_to_wav",
]
