from __future__ import annotations

from dataclasses import replace
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Iterable

from .config import database_path
from .models import (
    DialogSummary,
    SpeakerProfile,
    SpeakerSummary,
    TranscriptionResult,
    Utterance,
)
from .voiceprint import (
    EMBEDDING_MODEL,
    EMBEDDING_VERSION,
    VOICEPRINT_MATCH_MARGIN,
    VOICEPRINT_SIMILARITY_THRESHOLD,
    cosine_similarity,
)

VOICEPRINT_SCHEMA_METADATA_KEY = "voiceprint_schema_version"
LEGACY_DIALOG_TITLE = "Старые записи"
MEDIA_CLUSTER_SIMILARITY_THRESHOLD = 0.90
MEDIA_KNOWN_SPEAKER_THRESHOLD = 0.92
MEDIA_KNOWN_SPEAKER_MARGIN = 0.02
MEDIA_MIN_CLUSTER_UTTERANCES = 3
MEDIA_MIN_CLUSTER_SECONDS = 6.0
STRONG_EXISTING_SPEAKER_THRESHOLD = 0.985
DUPLICATE_SPEAKER_SIMILARITY_THRESHOLD = 0.99
SHORT_UNKNOWN_MAX_SECONDS = 3.0
SHORT_CONTEXT_GAP_SECONDS = 2.0
RESIDUAL_CONFIDENT_THRESHOLD = 0.965
RESIDUAL_WEAK_THRESHOLD = 0.985
RESIDUAL_CONTEXT_WINDOW_SECONDS = 10.0
RESIDUAL_CONTEXT_DOMINANCE = 0.60


class TranscriptRepository:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or database_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys=ON")
        self.initialize()

    def initialize(self) -> None:
        with self._lock, self._conn:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS app_metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS speaker (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    display_name TEXT NOT NULL,
                    canonical_speaker_id INTEGER REFERENCES speaker(id),
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS speaker_voiceprint (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    speaker_id INTEGER NOT NULL REFERENCES speaker(id),
                    embedding_model TEXT NOT NULL,
                    embedding_version TEXT NOT NULL,
                    vector_json TEXT NOT NULL,
                    source_utterance_id INTEGER REFERENCES utterances(id),
                    created_at REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS utterance_voiceprint (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    utterance_id INTEGER NOT NULL REFERENCES utterances(id),
                    embedding_model TEXT NOT NULL,
                    embedding_version TEXT NOT NULL,
                    vector_json TEXT NOT NULL,
                    quality_json TEXT,
                    created_at REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS dialog (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS utterances (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL CHECK(source IN ('self', 'remote')),
                    dialog_id INTEGER REFERENCES dialog(id),
                    device_name TEXT,
                    speaker_id INTEGER REFERENCES speaker(id),
                    started_at REAL NOT NULL,
                    ended_at REAL NOT NULL,
                    recognized_at REAL NOT NULL,
                    language TEXT,
                    language_probability REAL,
                    text TEXT NOT NULL,
                    duration_ms INTEGER NOT NULL
                )
                """
            )
            self._ensure_column("utterances", "dialog_id", "INTEGER REFERENCES dialog(id)")
            self._ensure_column("utterances", "device_name", "TEXT")
            self._ensure_column("utterances", "speaker_id", "INTEGER REFERENCES speaker(id)")
            self._reset_legacy_voiceprints_if_needed()
            self._copy_confirmed_voiceprints_to_utterance_voiceprints_locked()
            self._migrate_legacy_dialogs_if_needed()
            self._conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_utterances_dialog_started_at
                ON utterances(dialog_id, started_at, id)
                """
            )
            self._conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_utterances_started_at
                ON utterances(started_at, id)
                """
            )
            self._conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_utterances_speaker_id
                ON utterances(speaker_id)
                """
            )
            self._conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_speaker_voiceprint_speaker_id
                ON speaker_voiceprint(speaker_id)
                """
            )
            self._conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_utterance_voiceprint_unique
                ON utterance_voiceprint(utterance_id, embedding_model, embedding_version)
                """
            )
            self._conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_utterance_voiceprint_utterance_id
                ON utterance_voiceprint(utterance_id)
                """
            )
            self._repair_speaker_duplicates_locked()

    def create_dialog(self, title: str) -> DialogSummary:
        clean_title = title.strip()
        if not clean_title:
            raise ValueError("Dialog title cannot be empty.")
        now = time.time()
        with self._lock, self._conn:
            cursor = self._conn.execute(
                """
                INSERT INTO dialog (title, created_at, updated_at)
                VALUES (?, ?, ?)
                """,
                (clean_title, now, now),
            )
            dialog_id = int(cursor.lastrowid)
            return self._get_dialog_by_id_locked(dialog_id)

    def rename_dialog(self, dialog_id: int, title: str) -> DialogSummary:
        clean_title = title.strip()
        if not clean_title:
            raise ValueError("Dialog title cannot be empty.")
        with self._lock, self._conn:
            self._require_dialog_locked(dialog_id)
            self._conn.execute(
                "UPDATE dialog SET title = ?, updated_at = ? WHERE id = ?",
                (clean_title, time.time(), dialog_id),
            )
            return self._get_dialog_by_id_locked(dialog_id)

    def delete_dialog(self, dialog_id: int) -> None:
        with self._lock, self._conn:
            self._require_dialog_locked(dialog_id)
            rows = self._conn.execute(
                "SELECT id FROM utterances WHERE dialog_id = ?",
                (dialog_id,),
            ).fetchall()
            utterance_ids = [int(row["id"]) for row in rows]
            if utterance_ids:
                placeholders = ",".join("?" for _ in utterance_ids)
                self._conn.execute(
                    f"DELETE FROM speaker_voiceprint WHERE source_utterance_id IN ({placeholders})",
                    utterance_ids,
                )
                self._conn.execute(
                    f"DELETE FROM utterance_voiceprint WHERE utterance_id IN ({placeholders})",
                    utterance_ids,
                )
                self._conn.execute(
                    f"DELETE FROM utterances WHERE id IN ({placeholders})",
                    utterance_ids,
                )
            self._conn.execute("DELETE FROM dialog WHERE id = ?", (dialog_id,))
            self._cleanup_orphan_default_speakers_locked()

    def list_dialogs(self) -> list[DialogSummary]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT
                    d.id,
                    d.title,
                    d.created_at,
                    d.updated_at,
                    COUNT(u.id) AS utterance_count,
                    MAX(u.started_at) AS last_utterance_at
                FROM dialog AS d
                LEFT JOIN utterances AS u ON u.dialog_id = d.id
                GROUP BY d.id
                ORDER BY
                    COALESCE(MAX(u.started_at), d.updated_at) DESC,
                    d.created_at DESC,
                    d.id DESC
                """
            ).fetchall()
        return [self._row_to_dialog(row) for row in rows]

    def insert(self, result: TranscriptionResult, dialog_id: int) -> Utterance:
        with self._lock, self._conn:
            self._require_dialog_locked(dialog_id)
            return self._insert_result_locked(
                result,
                dialog_id,
                speaker_id=self._assign_speaker_locked(result, dialog_id=dialog_id),
            )

    def insert_media_results(
        self, results: Iterable[TranscriptionResult], dialog_id: int
    ) -> list[Utterance]:
        clean_results = [result for result in results if result.text]
        if not clean_results:
            return []
        with self._lock, self._conn:
            self._require_dialog_locked(dialog_id)
            speaker_ids = self._assign_media_speakers_locked(clean_results, dialog_id)
            utterances = [
                self._insert_result_locked(result, dialog_id, speaker_id=speaker_id)
                for result, speaker_id in zip(clean_results, speaker_ids)
            ]
            self._assign_short_unknown_speakers_locked(dialog_id)
            self._assign_residual_unknown_speakers_locked(dialog_id)
            self._repair_speaker_duplicates_locked()
            utterances = [
                self._get_utterance_by_id_locked(utterance.id)
                for utterance in utterances
            ]
        return utterances

    def assign_speaker_clusters(
        self,
        cluster_results: Iterable[TranscriptionResult],
        dialog_id: int | None = None,
    ) -> dict[int, int | None]:
        clean_results = [
            result
            for result in cluster_results
            if result.source == "remote"
            and result.local_cluster_id is not None
            and result.speaker_voiceprint
        ]
        if not clean_results:
            return {}
        with self._lock, self._conn:
            speaker_ids = self._assign_media_speakers_locked(clean_results, dialog_id)
            self._repair_speaker_duplicates_locked()
        assignments: dict[int, int | None] = {}
        for result, speaker_id in zip(clean_results, speaker_ids):
            if result.local_cluster_id is not None:
                assignments[result.local_cluster_id] = speaker_id
        return assignments

    def insert_assigned_result(
        self,
        result: TranscriptionResult,
        dialog_id: int,
        speaker_id: int | None,
    ) -> Utterance:
        with self._lock, self._conn:
            self._require_dialog_locked(dialog_id)
            resolved_speaker_id = (
                self._resolve_canonical_speaker_id_locked(speaker_id)
                if speaker_id is not None
                else None
            )
            utterance = self._insert_result_locked(
                result,
                dialog_id,
                speaker_id=resolved_speaker_id,
            )
            self._assign_short_unknown_speakers_locked(dialog_id)
            self._assign_residual_unknown_speakers_locked(dialog_id)
            self._repair_speaker_duplicates_locked()
            return self._get_utterance_by_id_locked(utterance.id)

    def cleanup_orphan_default_speakers(self) -> None:
        with self._lock, self._conn:
            self._cleanup_orphan_default_speakers_locked()

    def insert_utterance_voiceprint(
        self,
        utterance_id: int,
        vector: list[float],
        quality: dict[str, object] | None = None,
    ) -> None:
        with self._lock, self._conn:
            self._insert_utterance_voiceprint_locked(
                utterance_id=utterance_id,
                vector=vector,
                quality=quality,
            )

    def list_canonical_speaker_profiles(self) -> list[SpeakerProfile]:
        with self._lock:
            return self._speaker_profiles_locked()

    def score_voiceprint_against_speakers(
        self,
        vector: list[float],
        dialog_id: int | None = None,
    ) -> list[tuple[int, float, bool]]:
        with self._lock:
            ranked = self._rank_speaker_scores_locked(vector, dialog_id=dialog_id)
        return [
            (profile.speaker_id, score, profile.is_stable)
            for profile, score, _ in ranked
        ]

    def repair_speaker_duplicates(self) -> int:
        with self._lock, self._conn:
            return self._repair_speaker_duplicates_locked()

    def assign_short_unknown_speakers(self, dialog_id: int) -> list[Utterance]:
        with self._lock, self._conn:
            self._require_dialog_locked(dialog_id)
            changed = self._assign_short_unknown_speakers_locked(dialog_id)
            if changed:
                self._conn.execute(
                    "UPDATE dialog SET updated_at = ? WHERE id = ?",
                    (time.time(), dialog_id),
                )
        return self.list_utterances(dialog_id)

    def assign_residual_unknown_speakers(self, dialog_id: int) -> list[Utterance]:
        with self._lock, self._conn:
            self._require_dialog_locked(dialog_id)
            changed = self._assign_residual_unknown_speakers_locked(dialog_id)
            if changed:
                self._conn.execute(
                    "UPDATE dialog SET updated_at = ? WHERE id = ?",
                    (time.time(), dialog_id),
                )
            self._repair_speaker_duplicates_locked()
            self._cleanup_orphan_default_speakers_locked()
        return self.list_utterances(dialog_id)

    def list_utterances(self, dialog_id: int) -> list[Utterance]:
        with self._lock:
            self._require_dialog_locked(dialog_id)
            rows = self._conn.execute(
                """
                SELECT
                    u.id,
                    u.source,
                    u.dialog_id,
                    u.device_name,
                    COALESCE(s.canonical_speaker_id, s.id) AS speaker_id,
                    COALESCE(c.display_name, s.display_name) AS speaker_display_name,
                    u.started_at,
                    u.ended_at,
                    u.recognized_at,
                    u.language,
                    u.language_probability,
                    u.text,
                    u.duration_ms
                FROM utterances AS u
                LEFT JOIN speaker AS s ON u.speaker_id = s.id
                LEFT JOIN speaker AS c ON s.canonical_speaker_id = c.id
                WHERE u.dialog_id = ?
                ORDER BY u.started_at ASC, u.id ASC
                """,
                (dialog_id,),
            ).fetchall()
        return [self._row_to_utterance(row) for row in rows]

    def list_speakers(self) -> list[SpeakerSummary]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT
                    s.id,
                    s.display_name,
                    s.canonical_speaker_id,
                    COALESCE(c.display_name, s.display_name) AS canonical_display_name,
                    s.created_at,
                    s.updated_at,
                    COUNT(DISTINCT u.id) AS utterance_count,
                    COUNT(DISTINCT v.id) AS voiceprint_count
                FROM speaker AS s
                LEFT JOIN speaker AS c ON s.canonical_speaker_id = c.id
                LEFT JOIN utterances AS u ON u.speaker_id = s.id
                LEFT JOIN speaker_voiceprint AS v ON v.speaker_id = s.id
                GROUP BY s.id
                ORDER BY s.id ASC
                """
            ).fetchall()
        return [
            SpeakerSummary(
                id=int(row["id"]),
                display_name=row["display_name"],
                canonical_speaker_id=row["canonical_speaker_id"],
                canonical_display_name=row["canonical_display_name"],
                utterance_count=int(row["utterance_count"]),
                voiceprint_count=int(row["voiceprint_count"]),
                created_at=float(row["created_at"]),
                updated_at=float(row["updated_at"]),
            )
            for row in rows
        ]

    def rename_speaker(self, speaker_id: int, display_name: str) -> None:
        clean_name = display_name.strip()
        if not clean_name:
            raise ValueError("Speaker name cannot be empty.")
        canonical_id = self.resolve_canonical_speaker_id(speaker_id)
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE speaker SET display_name = ?, updated_at = ? WHERE id = ?",
                (clean_name, time.time(), canonical_id),
            )

    def merge_speakers(self, source_ids: list[int], target_id: int) -> None:
        target_canonical_id = self.resolve_canonical_speaker_id(target_id)
        source_canonical_ids = {
            self.resolve_canonical_speaker_id(source_id)
            for source_id in source_ids
            if source_id != target_id
        }
        source_canonical_ids.discard(target_canonical_id)
        if not source_canonical_ids:
            return
        now = time.time()
        with self._lock, self._conn:
            for source_id in sorted(source_canonical_ids):
                self._conn.execute(
                    """
                    UPDATE speaker
                    SET canonical_speaker_id = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (target_canonical_id, now, source_id),
                )
                self._conn.execute(
                    """
                    UPDATE speaker
                    SET canonical_speaker_id = ?, updated_at = ?
                    WHERE canonical_speaker_id = ?
                    """,
                    (target_canonical_id, now, source_id),
                )

    def delete_speaker_label(self, speaker_id: int) -> None:
        target_canonical_id = self.resolve_canonical_speaker_id(speaker_id)
        with self._lock, self._conn:
            speaker_rows = self._conn.execute("SELECT id FROM speaker").fetchall()
            speaker_ids = [
                int(row["id"])
                for row in speaker_rows
                if self._resolve_canonical_speaker_id_locked(int(row["id"]))
                == target_canonical_id
            ]
            if not speaker_ids:
                return
            placeholders = ",".join("?" for _ in speaker_ids)
            self._conn.execute(
                f"UPDATE utterances SET speaker_id = NULL WHERE speaker_id IN ({placeholders})",
                speaker_ids,
            )
            self._conn.execute(
                f"DELETE FROM speaker_voiceprint WHERE speaker_id IN ({placeholders})",
                speaker_ids,
            )
            self._conn.execute(
                f"UPDATE speaker SET canonical_speaker_id = NULL WHERE canonical_speaker_id IN ({placeholders})",
                speaker_ids,
            )
            self._conn.execute(
                f"UPDATE speaker SET canonical_speaker_id = NULL WHERE id IN ({placeholders})",
                speaker_ids,
            )
            self._conn.execute(
                f"DELETE FROM speaker WHERE id IN ({placeholders})",
                speaker_ids,
            )

    def resolve_canonical_speaker_id(self, speaker_id: int) -> int:
        with self._lock:
            return self._resolve_canonical_speaker_id_locked(speaker_id)

    def rebuild_dialog_speakers(self, dialog_id: int) -> list[Utterance]:
        with self._lock, self._conn:
            self._require_dialog_locked(dialog_id)
            rows = self._conn.execute(
                """
                SELECT
                    u.id,
                    u.source,
                    u.device_name,
                    u.started_at,
                    u.ended_at,
                    u.recognized_at,
                    u.language,
                    u.language_probability,
                    u.text,
                    v.vector_json
                FROM utterances AS u
                JOIN utterance_voiceprint AS v ON v.utterance_id = u.id
                WHERE u.dialog_id = ? AND u.source = 'remote'
                ORDER BY u.started_at ASC, u.id ASC
                """,
                (dialog_id,),
            ).fetchall()
            utterance_ids = [int(row["id"]) for row in rows]
            rebuilt_results: list[tuple[int, TranscriptionResult]] = []
            seen_utterance_ids: set[int] = set()
            for row in rows:
                utterance_id = int(row["id"])
                if utterance_id in seen_utterance_ids:
                    continue
                seen_utterance_ids.add(utterance_id)
                try:
                    vector = json.loads(row["vector_json"])
                except json.JSONDecodeError:
                    continue
                if not isinstance(vector, list) or not vector:
                    continue
                rebuilt_results.append(
                    (
                        utterance_id,
                        TranscriptionResult(
                            source=row["source"],
                            device_name=row["device_name"],
                            started_at=float(row["started_at"]),
                            ended_at=float(row["ended_at"]),
                            recognized_at=float(row["recognized_at"]),
                            language=row["language"],
                            language_probability=row["language_probability"],
                            text=row["text"],
                            speaker_voiceprint=[float(value) for value in vector],
                        ),
                    )
                )

            if utterance_ids:
                placeholders = ",".join("?" for _ in utterance_ids)
                self._conn.execute(
                    f"DELETE FROM speaker_voiceprint WHERE source_utterance_id IN ({placeholders})",
                    utterance_ids,
                )
                self._conn.execute(
                    f"UPDATE utterances SET speaker_id = NULL WHERE id IN ({placeholders})",
                    utterance_ids,
                )
            self._cleanup_orphan_default_speakers_locked()

            clustered_results = self._with_rebuilt_local_clusters(
                [result for _, result in rebuilt_results]
            )
            speaker_ids = self._assign_media_speakers_locked(
                clustered_results,
                dialog_id,
            )
            for (utterance_id, _), result, speaker_id in zip(
                rebuilt_results,
                clustered_results,
                speaker_ids,
            ):
                self._conn.execute(
                    "UPDATE utterances SET speaker_id = ? WHERE id = ?",
                    (speaker_id, utterance_id),
                )
                if speaker_id is not None and result.speaker_voiceprint is not None:
                    self._insert_voiceprint_locked(
                        speaker_id=speaker_id,
                        vector=result.speaker_voiceprint,
                        source_utterance_id=utterance_id,
                    )
            self._conn.execute(
                "UPDATE dialog SET updated_at = ? WHERE id = ?",
                (time.time(), dialog_id),
            )
            self._assign_short_unknown_speakers_locked(dialog_id)
            self._assign_residual_unknown_speakers_locked(dialog_id)
            self._repair_speaker_duplicates_locked()
            self._cleanup_orphan_default_speakers_locked()
        return self.list_utterances(dialog_id)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "TranscriptRepository":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @staticmethod
    def _row_to_utterance(row: sqlite3.Row) -> Utterance:
        return Utterance(
            id=int(row["id"]),
            source=row["source"],
            dialog_id=row["dialog_id"],
            device_name=row["device_name"],
            speaker_id=row["speaker_id"],
            speaker_display_name=row["speaker_display_name"],
            started_at=float(row["started_at"]),
            ended_at=float(row["ended_at"]),
            recognized_at=float(row["recognized_at"]),
            language=row["language"],
            language_probability=row["language_probability"],
            text=row["text"],
            duration_ms=int(row["duration_ms"]),
        )

    def _ensure_column(self, table: str, column: str, definition: str) -> None:
        columns = {
            row["name"]
            for row in self._conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
        if column not in columns:
            self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    @staticmethod
    def _row_to_dialog(row: sqlite3.Row) -> DialogSummary:
        last_utterance_at = row["last_utterance_at"]
        return DialogSummary(
            id=int(row["id"]),
            title=row["title"],
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            utterance_count=int(row["utterance_count"]),
            last_utterance_at=None if last_utterance_at is None else float(last_utterance_at),
        )

    def _insert_result_locked(
        self,
        result: TranscriptionResult,
        dialog_id: int,
        speaker_id: int | None,
    ) -> Utterance:
        cursor = self._conn.execute(
            """
            INSERT INTO utterances (
                source,
                dialog_id,
                device_name,
                speaker_id,
                started_at,
                ended_at,
                recognized_at,
                language,
                language_probability,
                text,
                duration_ms
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                result.source,
                dialog_id,
                result.device_name,
                speaker_id,
                result.started_at,
                result.ended_at,
                result.recognized_at,
                result.language,
                result.language_probability,
                result.text,
                result.duration_ms,
            ),
        )
        utterance_id = int(cursor.lastrowid)
        self._conn.execute(
            "UPDATE dialog SET updated_at = ? WHERE id = ?",
            (time.time(), dialog_id),
        )
        if result.source == "remote" and result.speaker_voiceprint is not None:
            self._insert_utterance_voiceprint_locked(
                utterance_id=utterance_id,
                vector=result.speaker_voiceprint,
                quality=result.voiceprint_quality
                or self._default_voiceprint_quality(result),
            )
        if (
            speaker_id is not None
            and result.speaker_voiceprint is not None
            and self._result_voiceprint_is_confirmed(result)
        ):
            self._insert_voiceprint_locked(
                speaker_id=speaker_id,
                vector=result.speaker_voiceprint,
                source_utterance_id=utterance_id,
            )
        return self._get_utterance_by_id_locked(utterance_id)

    def _require_dialog_locked(self, dialog_id: int) -> None:
        row = self._conn.execute(
            "SELECT id FROM dialog WHERE id = ?",
            (dialog_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"Dialog does not exist: {dialog_id}")

    def _assign_speaker_locked(
        self,
        result: TranscriptionResult,
        dialog_id: int | None = None,
    ) -> int | None:
        if result.assigned_speaker_id is not None:
            return self._resolve_canonical_speaker_id_locked(result.assigned_speaker_id)
        if result.source != "remote" or not result.speaker_voiceprint:
            return None

        speaker_id = self._match_existing_speaker_locked(
            result.speaker_voiceprint,
            threshold=VOICEPRINT_SIMILARITY_THRESHOLD,
            margin=VOICEPRINT_MATCH_MARGIN,
            dialog_id=dialog_id,
        )
        if speaker_id is not None:
            return speaker_id
        return self._create_speaker_locked()

    def _assign_media_speakers_locked(
        self,
        results: list[TranscriptionResult],
        dialog_id: int | None = None,
    ) -> list[int | None]:
        assignments: list[int | None] = [None] * len(results)
        clusters: dict[int, list[int]] = {}
        for index, result in enumerate(results):
            if result.assigned_speaker_id is not None:
                assignments[index] = self._resolve_canonical_speaker_id_locked(
                    result.assigned_speaker_id
                )
                continue
            if (
                result.source != "remote"
                or result.local_cluster_id is None
                or not result.speaker_voiceprint
            ):
                continue
            clusters.setdefault(result.local_cluster_id, []).append(index)

        for result_indexes in clusters.values():
            vectors = [
                results[index].speaker_voiceprint
                for index in result_indexes
                if results[index].speaker_voiceprint
            ]
            if not vectors:
                continue
            centroid = self._centroid(vectors)
            speaker_id = self._match_existing_speaker_locked(
                centroid,
                threshold=MEDIA_KNOWN_SPEAKER_THRESHOLD,
                margin=MEDIA_KNOWN_SPEAKER_MARGIN,
                dialog_id=dialog_id,
            )
            total_seconds = sum(
                max(0.0, results[index].ended_at - results[index].started_at)
                for index in result_indexes
            )
            is_stable_cluster = (
                len(result_indexes) >= MEDIA_MIN_CLUSTER_UTTERANCES
                or total_seconds >= MEDIA_MIN_CLUSTER_SECONDS
            )
            if speaker_id is None and is_stable_cluster:
                speaker_id = self._create_speaker_locked()
            if speaker_id is None:
                continue
            for index in result_indexes:
                assignments[index] = speaker_id
        return assignments

    def _match_existing_speaker_locked(
        self,
        vector: list[float],
        threshold: float = VOICEPRINT_SIMILARITY_THRESHOLD,
        margin: float = VOICEPRINT_MATCH_MARGIN,
        dialog_id: int | None = None,
    ) -> int | None:
        if dialog_id is not None:
            ranked_with_tiers = self._rank_speaker_scores_locked(
                vector,
                dialog_id=dialog_id,
            )
            if not ranked_with_tiers:
                return None
            best_profile, best_score, best_tier = ranked_with_tiers[0]
            if best_score < threshold:
                return None
            same_tier_scores = [
                score
                for _, score, tier in ranked_with_tiers[1:]
                if tier == best_tier
            ]
            second_same_tier = same_tier_scores[0] if same_tier_scores else -1.0
            if best_tier == 0:
                if not same_tier_scores or best_score - second_same_tier >= margin:
                    return best_profile.speaker_id
                if best_profile.is_stable and best_score >= STRONG_EXISTING_SPEAKER_THRESHOLD:
                    return best_profile.speaker_id
                return None
            if best_tier == 1 and (
                best_score - second_same_tier >= margin
                or best_score >= STRONG_EXISTING_SPEAKER_THRESHOLD
            ):
                return best_profile.speaker_id
            if best_tier == 2 and best_profile.is_stable:
                if (
                    best_score - second_same_tier >= margin
                    or best_score >= STRONG_EXISTING_SPEAKER_THRESHOLD
                ):
                    return best_profile.speaker_id
            return None

        profiles = {
            profile.speaker_id: profile for profile in self._speaker_profiles_locked()
        }
        profile_scores = self._speaker_profile_scores_locked(vector)
        ranked_scores = sorted(
            (
                (profiles[speaker_id], score)
                for speaker_id, score in profile_scores.items()
                if speaker_id in profiles
            ),
            key=lambda item: item[1],
            reverse=True,
        )
        if not ranked_scores:
            return None
        best_profile, best_score = ranked_scores[0]
        if best_score < threshold:
            return None
        if best_profile.is_default_name and not best_profile.is_stable:
            second_score = ranked_scores[1][1] if len(ranked_scores) > 1 else -1.0
            if best_score - second_score >= margin:
                return best_profile.speaker_id
            return None

        meaningful_scores = [
            score
            for profile, score in ranked_scores[1:]
            if profile.is_stable or not profile.is_default_name
        ]
        second_score = meaningful_scores[0] if meaningful_scores else -1.0
        has_clear_margin = best_score - second_score >= margin
        has_strong_stable_match = (
            best_profile.is_stable
            and best_score >= STRONG_EXISTING_SPEAKER_THRESHOLD
        )
        if has_clear_margin or has_strong_stable_match:
            return best_profile.speaker_id
        return None

    def _with_rebuilt_local_clusters(
        self, results: list[TranscriptionResult]
    ) -> list[TranscriptionResult]:
        clusters: list[tuple[int, list[float], int]] = []
        rebuilt: list[TranscriptionResult] = []
        for result in results:
            vector = result.speaker_voiceprint
            if not vector:
                rebuilt.append(result)
                continue
            best_cluster_id: int | None = None
            best_cluster_index = -1
            best_score = -1.0
            for cluster_index, (cluster_id, centroid, _) in enumerate(clusters):
                score = cosine_similarity(vector, centroid)
                if score > best_score:
                    best_score = score
                    best_cluster_id = cluster_id
                    best_cluster_index = cluster_index
            if best_cluster_id is None or best_score < MEDIA_CLUSTER_SIMILARITY_THRESHOLD:
                best_cluster_id = len(clusters) + 1
                clusters.append((best_cluster_id, vector, 1))
            else:
                cluster_id, centroid, count = clusters[best_cluster_index]
                clusters[best_cluster_index] = (
                    cluster_id,
                    self._centroid([centroid] * count + [vector]),
                    count + 1,
                )
            rebuilt.append(replace(result, local_cluster_id=best_cluster_id))
        return rebuilt

    @staticmethod
    def _centroid(vectors: list[list[float]]) -> list[float]:
        if not vectors:
            return []
        length = len(vectors[0])
        values = [
            sum(vector[index] for vector in vectors if len(vector) == length)
            / max(1, sum(1 for vector in vectors if len(vector) == length))
            for index in range(length)
        ]
        norm = sum(value * value for value in values) ** 0.5
        if norm <= 0:
            return values
        return [round(value / norm, 6) for value in values]

    @staticmethod
    def _default_voiceprint_quality(result: TranscriptionResult) -> dict[str, object]:
        return {
            "duration_ms": result.duration_ms,
            "local_cluster_id": result.local_cluster_id,
        }

    @staticmethod
    def _result_voiceprint_is_confirmed(result: TranscriptionResult) -> bool:
        if result.voiceprint_quality is None:
            return True
        value = result.voiceprint_quality.get("is_confident_voiceprint")
        if value is None:
            return True
        return bool(value)

    def _copy_confirmed_voiceprints_to_utterance_voiceprints_locked(self) -> None:
        self._conn.execute(
            """
            INSERT INTO utterance_voiceprint (
                utterance_id,
                embedding_model,
                embedding_version,
                vector_json,
                quality_json,
                created_at
            )
            SELECT
                v.source_utterance_id,
                v.embedding_model,
                v.embedding_version,
                MIN(v.vector_json),
                ?,
                MIN(v.created_at)
            FROM speaker_voiceprint AS v
            WHERE v.source_utterance_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1
                  FROM utterance_voiceprint AS uv
                  WHERE uv.utterance_id = v.source_utterance_id
                    AND uv.embedding_model = v.embedding_model
                    AND uv.embedding_version = v.embedding_version
              )
            GROUP BY v.source_utterance_id, v.embedding_model, v.embedding_version
            """,
            (json.dumps({"source": "speaker_voiceprint_migration"}),),
        )

    def _insert_utterance_voiceprint_locked(
        self,
        utterance_id: int,
        vector: list[float],
        quality: dict[str, object] | None = None,
    ) -> None:
        self._conn.execute(
            """
            INSERT OR IGNORE INTO utterance_voiceprint (
                utterance_id,
                embedding_model,
                embedding_version,
                vector_json,
                quality_json,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                utterance_id,
                EMBEDDING_MODEL,
                EMBEDDING_VERSION,
                json.dumps(vector, separators=(",", ":")),
                json.dumps(quality or {}, separators=(",", ":")),
                time.time(),
            ),
        )

    def _speaker_profiles_locked(self) -> list[SpeakerProfile]:
        speaker_rows = {
            int(row["id"]): row
            for row in self._conn.execute(
                """
                SELECT id, display_name, canonical_speaker_id
                FROM speaker
                """
            ).fetchall()
        }
        utterance_counts: dict[int, int] = {}
        for row in self._conn.execute(
            """
            SELECT speaker_id, COUNT(*) AS count
            FROM utterances
            WHERE speaker_id IS NOT NULL
            GROUP BY speaker_id
            """
        ).fetchall():
            canonical_id = self._resolve_canonical_speaker_id_locked(int(row["speaker_id"]))
            utterance_counts[canonical_id] = (
                utterance_counts.get(canonical_id, 0) + int(row["count"])
            )

        vectors_by_speaker: dict[int, list[list[float]]] = {}
        for row in self._conn.execute(
            """
            SELECT speaker_id, vector_json
            FROM speaker_voiceprint
            WHERE embedding_model = ? AND embedding_version = ?
            """,
            (EMBEDDING_MODEL, EMBEDDING_VERSION),
        ).fetchall():
            try:
                vector = json.loads(row["vector_json"])
            except json.JSONDecodeError:
                continue
            if not isinstance(vector, list) or not vector:
                continue
            canonical_id = self._resolve_canonical_speaker_id_locked(int(row["speaker_id"]))
            vectors_by_speaker.setdefault(canonical_id, []).append(
                [float(value) for value in vector]
            )

        profiles: list[SpeakerProfile] = []
        for speaker_id, vectors in vectors_by_speaker.items():
            row = speaker_rows.get(speaker_id)
            if row is None:
                continue
            display_name = str(row["display_name"])
            profiles.append(
                SpeakerProfile(
                    speaker_id=speaker_id,
                    display_name=display_name,
                    utterance_count=utterance_counts.get(speaker_id, 0),
                    voiceprint_count=len(vectors),
                    centroid=self._centroid(vectors),
                    is_default_name=display_name == f"Собеседник_{speaker_id}",
                )
            )
        return profiles

    def _speaker_profile_scores_locked(self, vector: list[float]) -> dict[int, float]:
        scores: dict[int, float] = {}
        for row in self._conn.execute(
            """
            SELECT speaker_id, vector_json
            FROM speaker_voiceprint
            WHERE embedding_model = ? AND embedding_version = ?
            """,
            (EMBEDDING_MODEL, EMBEDDING_VERSION),
        ).fetchall():
            try:
                existing_vector = json.loads(row["vector_json"])
            except json.JSONDecodeError:
                continue
            if not isinstance(existing_vector, list) or not existing_vector:
                continue
            speaker_id = self._resolve_canonical_speaker_id_locked(int(row["speaker_id"]))
            score = cosine_similarity(vector, [float(value) for value in existing_vector])
            if score > scores.get(speaker_id, -1.0):
                scores[speaker_id] = score
        return scores

    def _rank_speaker_scores_locked(
        self,
        vector: list[float],
        dialog_id: int | None = None,
    ) -> list[tuple[SpeakerProfile, float, int]]:
        profiles = {
            profile.speaker_id: profile for profile in self._speaker_profiles_locked()
        }
        current_dialog_speakers = (
            self._dialog_canonical_speaker_ids_locked(dialog_id)
            if dialog_id is not None
            else set()
        )
        ranked: list[tuple[SpeakerProfile, float, int]] = []
        for speaker_id, score in self._speaker_profile_scores_locked(vector).items():
            profile = profiles.get(speaker_id)
            if profile is None:
                continue
            if speaker_id in current_dialog_speakers:
                tier = 0
            elif not profile.is_default_name:
                tier = 1
            else:
                tier = 2
            ranked.append((profile, score, tier))
        return sorted(ranked, key=lambda item: (item[2], -item[1]))

    def _dialog_canonical_speaker_ids_locked(self, dialog_id: int) -> set[int]:
        rows = self._conn.execute(
            """
            SELECT DISTINCT COALESCE(s.canonical_speaker_id, s.id) AS speaker_id
            FROM utterances AS u
            JOIN speaker AS s ON u.speaker_id = s.id
            WHERE u.dialog_id = ? AND u.source = 'remote'
            """,
            (dialog_id,),
        ).fetchall()
        return {
            int(row["speaker_id"])
            for row in rows
            if row["speaker_id"] is not None
        }

    def _repair_speaker_duplicates_locked(self) -> int:
        profiles = [
            profile
            for profile in self._speaker_profiles_locked()
            if profile.is_default_name and profile.centroid
        ]
        pairs: list[tuple[float, SpeakerProfile, SpeakerProfile]] = []
        for left_index, left in enumerate(profiles):
            for right in profiles[left_index + 1 :]:
                score = cosine_similarity(left.centroid, right.centroid)
                if score >= DUPLICATE_SPEAKER_SIMILARITY_THRESHOLD:
                    pairs.append((score, left, right))
        pairs.sort(key=lambda item: item[0], reverse=True)

        merged_sources: set[int] = set()
        merge_count = 0
        now = time.time()
        for _, left, right in pairs:
            if left.speaker_id in merged_sources or right.speaker_id in merged_sources:
                continue
            ordered = sorted(
                [left, right],
                key=lambda profile: (
                    profile.utterance_count,
                    profile.voiceprint_count,
                    -profile.speaker_id,
                ),
                reverse=True,
            )
            target, source = ordered[0], ordered[1]
            if target.speaker_id == source.speaker_id:
                continue
            self._conn.execute(
                """
                UPDATE speaker
                SET canonical_speaker_id = ?, updated_at = ?
                WHERE id = ? AND canonical_speaker_id IS NULL
                """,
                (target.speaker_id, now, source.speaker_id),
            )
            self._conn.execute(
                """
                UPDATE speaker
                SET canonical_speaker_id = ?, updated_at = ?
                WHERE canonical_speaker_id = ?
                """,
                (target.speaker_id, now, source.speaker_id),
            )
            merged_sources.add(source.speaker_id)
            merge_count += 1
        return merge_count

    def _assign_short_unknown_speakers_locked(self, dialog_id: int) -> int:
        rows = self._conn.execute(
            """
            SELECT
                u.id,
                u.started_at,
                u.ended_at,
                COALESCE(s.canonical_speaker_id, s.id) AS speaker_id
            FROM utterances AS u
            LEFT JOIN speaker AS s ON u.speaker_id = s.id
            WHERE u.dialog_id = ? AND u.source = 'remote'
            ORDER BY u.started_at ASC, u.id ASC
            """,
            (dialog_id,),
        ).fetchall()
        changed = 0
        for index, row in enumerate(rows):
            if row["speaker_id"] is not None:
                continue
            started_at = float(row["started_at"])
            ended_at = float(row["ended_at"])
            if ended_at - started_at > SHORT_UNKNOWN_MAX_SECONDS:
                continue

            previous_row = next(
                (
                    rows[previous_index]
                    for previous_index in range(index - 1, -1, -1)
                    if rows[previous_index]["speaker_id"] is not None
                ),
                None,
            )
            next_row = next(
                (
                    rows[next_index]
                    for next_index in range(index + 1, len(rows))
                    if rows[next_index]["speaker_id"] is not None
                ),
                None,
            )
            if previous_row is None:
                continue
            previous_speaker_id = int(previous_row["speaker_id"])
            previous_gap = max(0.0, started_at - float(previous_row["ended_at"]))
            if previous_gap > SHORT_CONTEXT_GAP_SECONDS:
                continue
            utterance_id = int(row["id"])
            if self._has_strong_different_utterance_voiceprint_locked(
                utterance_id,
                previous_speaker_id,
            ):
                continue
            if next_row is not None:
                next_speaker_id = int(next_row["speaker_id"])
                next_gap = max(0.0, float(next_row["started_at"]) - ended_at)
                if (
                    next_gap <= SHORT_CONTEXT_GAP_SECONDS
                    and next_speaker_id != previous_speaker_id
                ):
                    continue
            self._conn.execute(
                "UPDATE utterances SET speaker_id = ? WHERE id = ?",
                (previous_speaker_id, utterance_id),
            )
            self._insert_confirmed_voiceprint_from_utterance_locked(
                speaker_id=previous_speaker_id,
                utterance_id=utterance_id,
            )
            changed += 1
        return changed

    def _assign_residual_unknown_speakers_locked(self, dialog_id: int) -> int:
        rows = self._conn.execute(
            """
            SELECT
                u.id,
                u.started_at,
                u.ended_at,
                COALESCE(s.canonical_speaker_id, s.id) AS speaker_id
            FROM utterances AS u
            LEFT JOIN speaker AS s ON u.speaker_id = s.id
            WHERE u.dialog_id = ? AND u.source = 'remote'
            ORDER BY u.started_at ASC, u.id ASC
            """,
            (dialog_id,),
        ).fetchall()
        changed = 0
        for index, row in enumerate(rows):
            if row["speaker_id"] is not None:
                continue
            utterance_id = int(row["id"])
            vector, quality = self._utterance_voiceprint_locked(utterance_id)
            speaker_id: int | None = None
            if vector is not None:
                speaker_id = self._match_residual_voiceprint_locked(
                    vector,
                    quality,
                    dialog_id,
                )
            if speaker_id is None:
                speaker_id = self._contextual_speaker_for_unknown_locked(
                    rows,
                    index,
                    vector,
                    dialog_id,
                )
            if speaker_id is None:
                continue
            self._conn.execute(
                "UPDATE utterances SET speaker_id = ? WHERE id = ?",
                (speaker_id, utterance_id),
            )
            self._insert_confirmed_voiceprint_from_utterance_locked(
                speaker_id=speaker_id,
                utterance_id=utterance_id,
            )
            changed += 1
        return changed

    def _match_residual_voiceprint_locked(
        self,
        vector: list[float],
        quality: dict[str, object],
        dialog_id: int,
    ) -> int | None:
        ranked = self._rank_speaker_scores_locked(vector, dialog_id=dialog_id)
        if not ranked:
            return None
        best_profile, best_score, best_tier = ranked[0]
        is_confident = quality.get("is_confident_voiceprint") is True
        if is_confident:
            if best_tier == 0 and best_score >= RESIDUAL_CONFIDENT_THRESHOLD:
                return best_profile.speaker_id
            same_tier_scores = [
                score for _, score, tier in ranked[1:] if tier == best_tier
            ]
            second_same_tier = same_tier_scores[0] if same_tier_scores else -1.0
            if (
                best_score >= STRONG_EXISTING_SPEAKER_THRESHOLD
                and best_profile.is_stable
                and best_score - second_same_tier >= VOICEPRINT_MATCH_MARGIN
            ):
                return best_profile.speaker_id
        elif best_tier == 0 and best_score >= RESIDUAL_WEAK_THRESHOLD:
            return best_profile.speaker_id
        return None

    def _contextual_speaker_for_unknown_locked(
        self,
        rows: list[sqlite3.Row],
        index: int,
        vector: list[float] | None,
        dialog_id: int,
    ) -> int | None:
        row = rows[index]
        started_at = float(row["started_at"])
        ended_at = float(row["ended_at"])
        window_start = started_at - RESIDUAL_CONTEXT_WINDOW_SECONDS
        window_end = ended_at + RESIDUAL_CONTEXT_WINDOW_SECONDS
        weights: dict[int, float] = {}
        for candidate in rows:
            speaker_id = candidate["speaker_id"]
            if speaker_id is None:
                continue
            overlap = min(window_end, float(candidate["ended_at"])) - max(
                window_start,
                float(candidate["started_at"]),
            )
            if overlap <= 0:
                continue
            canonical_id = int(speaker_id)
            weights[canonical_id] = weights.get(canonical_id, 0.0) + overlap
        if not weights:
            return None
        total_weight = sum(weights.values())
        candidate_id, candidate_weight = max(weights.items(), key=lambda item: item[1])
        if (
            len(weights) > 1
            and total_weight > 0
            and candidate_weight / total_weight < RESIDUAL_CONTEXT_DOMINANCE
        ):
            return None
        if vector is not None and self._has_strong_different_vector_locked(
            vector,
            candidate_id,
            dialog_id,
        ):
            return None
        return candidate_id

    def _has_strong_different_vector_locked(
        self,
        vector: list[float],
        speaker_id: int,
        dialog_id: int | None,
    ) -> bool:
        profiles = {
            profile.speaker_id: profile for profile in self._speaker_profiles_locked()
        }
        ranked = sorted(
            (
                (profiles[scored_speaker_id], score)
                for scored_speaker_id, score in self._speaker_profile_scores_locked(
                    vector
                ).items()
                if scored_speaker_id in profiles
            ),
            key=lambda item: item[1],
            reverse=True,
        )
        if not ranked:
            return False
        best_profile, best_score = ranked[0]
        second_score = ranked[1][1] if len(ranked) > 1 else -1.0
        return (
            best_profile.speaker_id != speaker_id
            and best_profile.is_stable
            and best_score >= VOICEPRINT_SIMILARITY_THRESHOLD
            and best_score - second_score >= VOICEPRINT_MATCH_MARGIN
        )

    def _utterance_voiceprint_locked(
        self,
        utterance_id: int,
    ) -> tuple[list[float] | None, dict[str, object]]:
        row = self._conn.execute(
            """
            SELECT vector_json, quality_json
            FROM utterance_voiceprint
            WHERE utterance_id = ?
              AND embedding_model = ?
              AND embedding_version = ?
            LIMIT 1
            """,
            (utterance_id, EMBEDDING_MODEL, EMBEDDING_VERSION),
        ).fetchone()
        if row is None:
            return None, {}
        try:
            vector = json.loads(row["vector_json"])
        except json.JSONDecodeError:
            vector = None
        if not isinstance(vector, list) or not vector:
            vector = None
        quality: dict[str, object] = {}
        if row["quality_json"]:
            try:
                raw_quality = json.loads(row["quality_json"])
            except json.JSONDecodeError:
                raw_quality = {}
            if isinstance(raw_quality, dict):
                quality = raw_quality
        return (
            None if vector is None else [float(value) for value in vector],
            quality,
        )

    def _has_strong_different_utterance_voiceprint_locked(
        self,
        utterance_id: int,
        speaker_id: int,
    ) -> bool:
        row = self._conn.execute(
            """
            SELECT vector_json, quality_json
            FROM utterance_voiceprint
            WHERE utterance_id = ?
              AND embedding_model = ?
              AND embedding_version = ?
            LIMIT 1
            """,
            (utterance_id, EMBEDDING_MODEL, EMBEDDING_VERSION),
        ).fetchone()
        if row is None:
            return False
        try:
            vector = json.loads(row["vector_json"])
        except json.JSONDecodeError:
            return False
        if not isinstance(vector, list) or not vector:
            return False
        profiles = {profile.speaker_id: profile for profile in self._speaker_profiles_locked()}
        ranked_scores = sorted(
            (
                (profiles[scored_speaker_id], score)
                for scored_speaker_id, score in self._speaker_profile_scores_locked(
                    [float(value) for value in vector]
                ).items()
                if scored_speaker_id in profiles
            ),
            key=lambda item: item[1],
            reverse=True,
        )
        if not ranked_scores:
            return False
        best_profile, best_score = ranked_scores[0]
        second_score = ranked_scores[1][1] if len(ranked_scores) > 1 else -1.0
        return (
            best_profile.speaker_id != speaker_id
            and best_profile.is_stable
            and best_score >= VOICEPRINT_SIMILARITY_THRESHOLD
            and best_score - second_score >= VOICEPRINT_MATCH_MARGIN
        )

    def _reset_legacy_voiceprints_if_needed(self) -> None:
        current_version = self._get_metadata_locked(VOICEPRINT_SCHEMA_METADATA_KEY)
        if current_version == EMBEDDING_VERSION:
            return
        self._conn.execute("UPDATE utterances SET speaker_id = NULL")
        self._conn.execute("DELETE FROM speaker_voiceprint")
        self._conn.execute("DELETE FROM speaker")
        self._conn.execute(
            "DELETE FROM sqlite_sequence WHERE name IN ('speaker', 'speaker_voiceprint')"
        )
        self._set_metadata_locked(VOICEPRINT_SCHEMA_METADATA_KEY, EMBEDDING_VERSION)

    def _migrate_legacy_dialogs_if_needed(self) -> None:
        row = self._conn.execute(
            "SELECT COUNT(*) AS count FROM utterances WHERE dialog_id IS NULL"
        ).fetchone()
        if row is None or int(row["count"]) == 0:
            return

        stats = self._conn.execute(
            """
            SELECT
                MIN(started_at) AS first_started_at,
                MAX(started_at) AS last_started_at
            FROM utterances
            WHERE dialog_id IS NULL
            """
        ).fetchone()
        now = time.time()
        created_at = (
            now if stats is None or stats["first_started_at"] is None
            else float(stats["first_started_at"])
        )
        updated_at = (
            now if stats is None or stats["last_started_at"] is None
            else float(stats["last_started_at"])
        )
        cursor = self._conn.execute(
            """
            INSERT INTO dialog (title, created_at, updated_at)
            VALUES (?, ?, ?)
            """,
            (LEGACY_DIALOG_TITLE, created_at, updated_at),
        )
        legacy_dialog_id = int(cursor.lastrowid)
        self._conn.execute(
            "UPDATE utterances SET dialog_id = ? WHERE dialog_id IS NULL",
            (legacy_dialog_id,),
        )

    def _get_metadata_locked(self, key: str) -> str | None:
        row = self._conn.execute(
            "SELECT value FROM app_metadata WHERE key = ?",
            (key,),
        ).fetchone()
        return None if row is None else str(row["value"])

    def _set_metadata_locked(self, key: str, value: str) -> None:
        now = time.time()
        self._conn.execute(
            """
            INSERT INTO app_metadata (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (key, value, now),
        )

    def _create_speaker_locked(self) -> int:
        now = time.time()
        cursor = self._conn.execute(
            """
            INSERT INTO speaker (display_name, canonical_speaker_id, created_at, updated_at)
            VALUES (?, NULL, ?, ?)
            """,
            ("", now, now),
        )
        speaker_id = int(cursor.lastrowid)
        self._conn.execute(
            "UPDATE speaker SET display_name = ? WHERE id = ?",
            (f"Собеседник_{speaker_id}", speaker_id),
        )
        return speaker_id

    def _cleanup_orphan_default_speakers_locked(self) -> None:
        self._conn.execute(
            """
            DELETE FROM speaker
            WHERE canonical_speaker_id IS NULL
              AND display_name = 'Собеседник_' || id
              AND id NOT IN (
                  SELECT speaker_id FROM utterances WHERE speaker_id IS NOT NULL
              )
              AND id NOT IN (
                  SELECT speaker_id FROM speaker_voiceprint
              )
              AND id NOT IN (
                  SELECT canonical_speaker_id
                  FROM speaker
                  WHERE canonical_speaker_id IS NOT NULL
              )
            """
        )

    def _get_dialog_by_id_locked(self, dialog_id: int) -> DialogSummary:
        row = self._conn.execute(
            """
            SELECT
                d.id,
                d.title,
                d.created_at,
                d.updated_at,
                COUNT(u.id) AS utterance_count,
                MAX(u.started_at) AS last_utterance_at
            FROM dialog AS d
            LEFT JOIN utterances AS u ON u.dialog_id = d.id
            WHERE d.id = ?
            GROUP BY d.id
            """,
            (dialog_id,),
        ).fetchone()
        if row is None:
            raise RuntimeError(f"Dialog was not found: {dialog_id}")
        return self._row_to_dialog(row)

    def _insert_voiceprint_locked(
        self, speaker_id: int, vector: list[float], source_utterance_id: int
    ) -> None:
        existing = self._conn.execute(
            """
            SELECT id
            FROM speaker_voiceprint
            WHERE speaker_id = ?
              AND source_utterance_id = ?
              AND embedding_model = ?
              AND embedding_version = ?
            LIMIT 1
            """,
            (speaker_id, source_utterance_id, EMBEDDING_MODEL, EMBEDDING_VERSION),
        ).fetchone()
        if existing is not None:
            return
        self._conn.execute(
            """
            INSERT INTO speaker_voiceprint (
                speaker_id,
                embedding_model,
                embedding_version,
                vector_json,
                source_utterance_id,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                speaker_id,
                EMBEDDING_MODEL,
                EMBEDDING_VERSION,
                json.dumps(vector, separators=(",", ":")),
                source_utterance_id,
                time.time(),
            ),
        )

    def _insert_confirmed_voiceprint_from_utterance_locked(
        self,
        speaker_id: int,
        utterance_id: int,
    ) -> None:
        row = self._conn.execute(
            """
            SELECT vector_json, quality_json
            FROM utterance_voiceprint
            WHERE utterance_id = ?
              AND embedding_model = ?
              AND embedding_version = ?
            LIMIT 1
            """,
            (utterance_id, EMBEDDING_MODEL, EMBEDDING_VERSION),
        ).fetchone()
        if row is None:
            return
        quality_json = row["quality_json"]
        if quality_json:
            try:
                quality = json.loads(quality_json)
            except json.JSONDecodeError:
                quality = {}
            if (
                isinstance(quality, dict)
                and quality.get("is_confident_voiceprint") is False
            ):
                return
        try:
            vector = json.loads(row["vector_json"])
        except json.JSONDecodeError:
            return
        if not isinstance(vector, list) or not vector:
            return
        self._insert_voiceprint_locked(
            speaker_id=speaker_id,
            vector=[float(value) for value in vector],
            source_utterance_id=utterance_id,
        )

    def _resolve_canonical_speaker_id_locked(self, speaker_id: int) -> int:
        seen: set[int] = set()
        current = speaker_id
        while True:
            if current in seen:
                return current
            seen.add(current)
            row = self._conn.execute(
                "SELECT canonical_speaker_id FROM speaker WHERE id = ?",
                (current,),
            ).fetchone()
            if row is None:
                return current
            canonical = row["canonical_speaker_id"]
            if canonical is None:
                return current
            current = int(canonical)

    def _get_utterance_by_id_locked(self, utterance_id: int) -> Utterance:
        row = self._conn.execute(
            """
            SELECT
                u.id,
                u.source,
                u.dialog_id,
                u.device_name,
                COALESCE(s.canonical_speaker_id, s.id) AS speaker_id,
                COALESCE(c.display_name, s.display_name) AS speaker_display_name,
                u.started_at,
                u.ended_at,
                u.recognized_at,
                u.language,
                u.language_probability,
                u.text,
                u.duration_ms
            FROM utterances AS u
            LEFT JOIN speaker AS s ON u.speaker_id = s.id
            LEFT JOIN speaker AS c ON s.canonical_speaker_id = c.id
            WHERE u.id = ?
            """,
            (utterance_id,),
        ).fetchone()
        if row is None:
            raise RuntimeError(f"Inserted utterance was not found: {utterance_id}")
        return self._row_to_utterance(row)


def insert_many(
    repository: TranscriptRepository, results: Iterable[TranscriptionResult], dialog_id: int
) -> list[Utterance]:
    return [repository.insert(result, dialog_id) for result in results]
