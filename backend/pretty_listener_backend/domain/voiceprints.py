from __future__ import annotations

import base64
import json
import os
from typing import Literal, cast
from uuid import UUID

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from pretty_listener_backend.db.base import utc_now
from pretty_listener_backend.db.locking import lock_owner
from pretty_listener_backend.db.models import (
    Speaker,
    SpeakerVoiceprint,
    Utterance,
    UtteranceVoiceprint,
    VoiceprintConsent,
)
from pretty_listener_backend.domain.schemas import (
    VoiceprintConsentCreate,
    VoiceprintConsentRead,
    VoiceprintCreate,
    VoiceprintRead,
)
from pretty_listener_backend.errors import AppError, not_found
from pretty_listener_backend.events.outbox import add_domain_change
from pretty_listener_backend.ids import new_uuid7
from pretty_listener_backend.settings import AppSettings


class VoiceprintCipher:
    def __init__(self, encoded_key: str) -> None:
        try:
            key = base64.b64decode(encoded_key, validate=True)
        except ValueError as exc:
            raise AppError(
                "VOICEPRINT_ENCRYPTION_UNAVAILABLE",
                "Voiceprint encryption is not configured",
                status_code=503,
            ) from exc
        if len(key) != 32:
            raise AppError(
                "VOICEPRINT_ENCRYPTION_UNAVAILABLE",
                "Voiceprint encryption is not configured",
                status_code=503,
            )
        self._aesgcm = AESGCM(key)

    def encrypt(self, vector: list[float], associated_data: bytes) -> tuple[bytes, bytes]:
        nonce = os.urandom(12)
        plaintext = json.dumps(vector, separators=(",", ":"), allow_nan=False).encode("utf-8")
        return self._aesgcm.encrypt(nonce, plaintext, associated_data), nonce

    def decrypt(self, ciphertext: bytes, nonce: bytes, associated_data: bytes) -> list[float]:
        try:
            raw = self._aesgcm.decrypt(nonce, ciphertext, associated_data)
            values = json.loads(raw)
            if not isinstance(values, list):
                raise ValueError("Vector payload is not a list")
            return [float(value) for value in values]
        except Exception as exc:
            raise AppError(
                "VOICEPRINT_DECRYPTION_FAILED",
                "The stored voiceprint could not be decrypted",
                status_code=500,
            ) from exc


class VoiceprintService:
    def __init__(
        self,
        session: AsyncSession,
        settings: AppSettings,
        owner_id: UUID,
        correlation_id: str,
    ) -> None:
        self.session = session
        self.settings = settings
        self.owner_id = owner_id
        self.correlation_id = correlation_id

    async def active_consent(self) -> VoiceprintConsent | None:
        return cast(
            VoiceprintConsent | None,
            await self.session.scalar(
                select(VoiceprintConsent)
                .where(
                    VoiceprintConsent.owner_id == self.owner_id,
                    VoiceprintConsent.withdrawn_at.is_(None),
                    VoiceprintConsent.deleted_at.is_(None),
                )
                .order_by(VoiceprintConsent.granted_at.desc())
                .limit(1)
            ),
        )

    async def grant_consent(self, data: VoiceprintConsentCreate) -> VoiceprintConsent:
        await lock_owner(self.session, self.owner_id)
        existing = await self.active_consent()
        if existing is not None:
            if existing.policy_version == data.policy_version:
                return existing
            raise AppError(
                "VOICEPRINT_CONSENT_ALREADY_ACTIVE",
                "Withdraw the active consent before accepting a new policy version",
                status_code=409,
                details={"active_policy_version": existing.policy_version},
            )
        now = utc_now()
        evidence = dict(data.evidence)
        evidence["legal_basis_confirmed"] = True
        consent = VoiceprintConsent(
            owner_id=self.owner_id,
            policy_version=data.policy_version,
            evidence=evidence,
            granted_at=now,
        )
        self.session.add(consent)
        await self.session.flush()
        await add_domain_change(
            self.session,
            self.settings,
            owner_id=self.owner_id,
            entity_type="voiceprint_consent",
            entity_id=consent.id,
            operation="upsert",
            server_version=consent.server_version,
            payload=VoiceprintConsentRead.model_validate(consent).model_dump(mode="json"),
            correlation_id=self.correlation_id,
        )
        return consent

    async def withdraw_consent(self) -> None:
        await lock_owner(self.session, self.owner_id)
        consents = list(
            await self.session.scalars(
                select(VoiceprintConsent).where(
                    VoiceprintConsent.owner_id == self.owner_id,
                    VoiceprintConsent.withdrawn_at.is_(None),
                    VoiceprintConsent.deleted_at.is_(None),
                )
            )
        )
        if not consents:
            return
        now = utc_now()
        for consent in consents:
            consent.withdrawn_at = now
            consent.deleted_at = now
            consent.updated_at = now
            consent.server_version += 1

        speaker_prints = list(
            await self.session.scalars(
                select(SpeakerVoiceprint).where(SpeakerVoiceprint.owner_id == self.owner_id)
            )
        )
        utterance_prints = list(
            await self.session.scalars(
                select(UtteranceVoiceprint).where(UtteranceVoiceprint.owner_id == self.owner_id)
            )
        )
        all_voiceprints: list[SpeakerVoiceprint | UtteranceVoiceprint] = [
            *speaker_prints,
            *utterance_prints,
        ]
        for voiceprint in all_voiceprints:
            await add_domain_change(
                self.session,
                self.settings,
                owner_id=self.owner_id,
                entity_type=voiceprint.__tablename__,
                entity_id=voiceprint.id,
                operation="delete",
                server_version=voiceprint.server_version + 1,
                payload={"id": str(voiceprint.id), "deleted_at": now.isoformat()},
                correlation_id=self.correlation_id,
            )
        await self.session.execute(
            delete(SpeakerVoiceprint).where(SpeakerVoiceprint.owner_id == self.owner_id)
        )
        await self.session.execute(
            delete(UtteranceVoiceprint).where(UtteranceVoiceprint.owner_id == self.owner_id)
        )
        for consent in consents:
            await add_domain_change(
                self.session,
                self.settings,
                owner_id=self.owner_id,
                entity_type="voiceprint_consent",
                entity_id=consent.id,
                operation="delete",
                server_version=consent.server_version,
                payload={"id": str(consent.id), "withdrawn_at": now.isoformat()},
                correlation_id=self.correlation_id,
            )

    async def upload_speaker_voiceprint(
        self, speaker_id: UUID, data: VoiceprintCreate
    ) -> SpeakerVoiceprint:
        await lock_owner(self.session, self.owner_id)
        await self._require_consent()
        speaker = await self.session.scalar(
            select(Speaker).where(
                Speaker.id == speaker_id,
                Speaker.owner_id == self.owner_id,
                Speaker.deleted_at.is_(None),
            )
        )
        if speaker is None:
            raise not_found("Speaker")
        if data.source_utterance_id is not None:
            utterance = await self._owned_utterance(data.source_utterance_id)
            if utterance is None:
                raise not_found("Source utterance")
        entity_id = data.id or new_uuid7()
        existing = await self.session.scalar(
            select(SpeakerVoiceprint).where(
                SpeakerVoiceprint.id == entity_id,
                SpeakerVoiceprint.owner_id == self.owner_id,
            )
        )
        if existing is not None:
            return existing
        await self._ensure_voiceprint_id_available(entity_id)
        aad = self._aad("speaker_voiceprint", entity_id, data.model, data.model_version)
        encrypted, nonce = self._cipher().encrypt(data.vector, aad)
        voiceprint = SpeakerVoiceprint(
            id=entity_id,
            owner_id=self.owner_id,
            speaker_id=speaker_id,
            model=data.model,
            model_version=data.model_version,
            encrypted_vector=encrypted,
            encryption_nonce=nonce,
            quality=data.quality,
            source_utterance_id=data.source_utterance_id,
        )
        self.session.add(voiceprint)
        await self.session.flush()
        await self._record_voiceprint("speaker_voiceprint", voiceprint, speaker_id=speaker_id)
        return voiceprint

    async def upload_utterance_voiceprint(
        self, utterance_id: UUID, data: VoiceprintCreate
    ) -> UtteranceVoiceprint:
        await lock_owner(self.session, self.owner_id)
        await self._require_consent()
        utterance = await self._owned_utterance(utterance_id)
        if utterance is None:
            raise not_found("Utterance")
        entity_id = data.id or new_uuid7()
        existing = await self.session.scalar(
            select(UtteranceVoiceprint).where(
                UtteranceVoiceprint.id == entity_id,
                UtteranceVoiceprint.owner_id == self.owner_id,
            )
        )
        if existing is not None:
            return existing
        await self._ensure_voiceprint_id_available(entity_id)
        aad = self._aad("utterance_voiceprint", entity_id, data.model, data.model_version)
        encrypted, nonce = self._cipher().encrypt(data.vector, aad)
        voiceprint = UtteranceVoiceprint(
            id=entity_id,
            owner_id=self.owner_id,
            utterance_id=utterance_id,
            model=data.model,
            model_version=data.model_version,
            encrypted_vector=encrypted,
            encryption_nonce=nonce,
            quality=data.quality,
        )
        self.session.add(voiceprint)
        await self.session.flush()
        await self._record_voiceprint("utterance_voiceprint", voiceprint, utterance_id=utterance_id)
        return voiceprint

    async def list_speaker_voiceprints(self, speaker_id: UUID) -> list[VoiceprintRead]:
        await self._require_consent()
        speaker = await self.session.scalar(
            select(Speaker.id).where(Speaker.id == speaker_id, Speaker.owner_id == self.owner_id)
        )
        if speaker is None:
            raise not_found("Speaker")
        rows = await self.session.scalars(
            select(SpeakerVoiceprint)
            .where(
                SpeakerVoiceprint.owner_id == self.owner_id,
                SpeakerVoiceprint.speaker_id == speaker_id,
            )
            .order_by(SpeakerVoiceprint.created_at, SpeakerVoiceprint.id)
        )
        return [self.speaker_read(row) for row in rows]

    async def list_utterance_voiceprints(self, utterance_id: UUID) -> list[VoiceprintRead]:
        await self._require_consent()
        if await self._owned_utterance(utterance_id) is None:
            raise not_found("Utterance")
        rows = await self.session.scalars(
            select(UtteranceVoiceprint)
            .where(
                UtteranceVoiceprint.owner_id == self.owner_id,
                UtteranceVoiceprint.utterance_id == utterance_id,
            )
            .order_by(UtteranceVoiceprint.created_at, UtteranceVoiceprint.id)
        )
        return [self.utterance_read(row) for row in rows]

    def speaker_read(self, voiceprint: SpeakerVoiceprint) -> VoiceprintRead:
        vector = self._decrypt("speaker_voiceprint", voiceprint)
        return VoiceprintRead(
            id=voiceprint.id,
            server_version=voiceprint.server_version,
            created_at=voiceprint.created_at,
            updated_at=voiceprint.updated_at,
            deleted_at=voiceprint.deleted_at,
            speaker_id=voiceprint.speaker_id,
            model=voiceprint.model,
            model_version=voiceprint.model_version,
            vector=vector,
            quality=voiceprint.quality,
            source_utterance_id=voiceprint.source_utterance_id,
        )

    def utterance_read(self, voiceprint: UtteranceVoiceprint) -> VoiceprintRead:
        vector = self._decrypt("utterance_voiceprint", voiceprint)
        return VoiceprintRead(
            id=voiceprint.id,
            server_version=voiceprint.server_version,
            created_at=voiceprint.created_at,
            updated_at=voiceprint.updated_at,
            deleted_at=voiceprint.deleted_at,
            utterance_id=voiceprint.utterance_id,
            model=voiceprint.model,
            model_version=voiceprint.model_version,
            vector=vector,
            quality=voiceprint.quality,
        )

    async def _record_voiceprint(
        self,
        entity_type: Literal["speaker_voiceprint", "utterance_voiceprint"],
        voiceprint: SpeakerVoiceprint | UtteranceVoiceprint,
        *,
        speaker_id: UUID | None = None,
        utterance_id: UUID | None = None,
    ) -> None:
        # The change log stores only a reference. Plain vectors stay encrypted at rest.
        payload = {
            "id": str(voiceprint.id),
            "speaker_id": str(speaker_id) if speaker_id else None,
            "utterance_id": str(utterance_id) if utterance_id else None,
            "model": voiceprint.model,
            "model_version": voiceprint.model_version,
            "quality": voiceprint.quality,
            "server_version": voiceprint.server_version,
        }
        await add_domain_change(
            self.session,
            self.settings,
            owner_id=self.owner_id,
            entity_type=entity_type,
            entity_id=voiceprint.id,
            operation="upsert",
            server_version=voiceprint.server_version,
            payload=payload,
            correlation_id=self.correlation_id,
        )

    async def _require_consent(self) -> VoiceprintConsent:
        consent = await self.active_consent()
        if consent is None:
            raise AppError(
                "VOICEPRINT_CONSENT_REQUIRED",
                "Active Cloud Voiceprints Consent is required",
                status_code=403,
            )
        return consent

    async def _owned_utterance(self, utterance_id: UUID) -> Utterance | None:
        return cast(
            Utterance | None,
            await self.session.scalar(
                select(Utterance).where(
                    Utterance.id == utterance_id,
                    Utterance.owner_id == self.owner_id,
                    Utterance.deleted_at.is_(None),
                )
            ),
        )

    async def _ensure_voiceprint_id_available(self, entity_id: UUID) -> None:
        speaker_id = await self.session.scalar(
            select(SpeakerVoiceprint.id).where(SpeakerVoiceprint.id == entity_id)
        )
        utterance_id = await self.session.scalar(
            select(UtteranceVoiceprint.id).where(UtteranceVoiceprint.id == entity_id)
        )
        if speaker_id is not None or utterance_id is not None:
            raise AppError(
                "ENTITY_ID_UNAVAILABLE",
                "The supplied cloud entity ID is unavailable",
                status_code=409,
            )

    def _cipher(self) -> VoiceprintCipher:
        if self.settings.voiceprint_master_key is None:
            raise AppError(
                "VOICEPRINT_ENCRYPTION_UNAVAILABLE",
                "Voiceprint encryption is not configured",
                status_code=503,
            )
        return VoiceprintCipher(self.settings.voiceprint_master_key.get_secret_value())

    def _aad(self, entity_type: str, entity_id: UUID, model: str, model_version: str) -> bytes:
        return f"{self.owner_id}:{entity_type}:{entity_id}:{model}:{model_version}".encode()

    def _decrypt(
        self,
        entity_type: str,
        voiceprint: SpeakerVoiceprint | UtteranceVoiceprint,
    ) -> list[float]:
        aad = self._aad(
            entity_type,
            voiceprint.id,
            voiceprint.model,
            voiceprint.model_version,
        )
        return self._cipher().decrypt(
            voiceprint.encrypted_vector,
            voiceprint.encryption_nonce,
            aad,
        )
