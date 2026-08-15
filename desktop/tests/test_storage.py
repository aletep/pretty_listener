from __future__ import annotations

import json
import math
import sqlite3
import tempfile
import unittest
from pathlib import Path

from pretty_listener.models import SpeakerActivity, SpeakerTurn, TranscriptionResult
from pretty_listener.neural_voiceprint import (
    WESPEAKER_EMBEDDING_MODEL,
    WESPEAKER_EMBEDDING_VERSION,
)
from pretty_listener.storage import (
    LEGACY_DIALOG_TITLE,
    MAX_DIALOG_SUMMARY_TEXT_LENGTH,
    MAX_UTTERANCE_TEXT_LENGTH,
    RevisionConflictError,
    TranscriptRepository,
)
from pretty_listener.voiceprint import EMBEDDING_MODEL, EMBEDDING_VERSION


class TranscriptRepositoryTest(unittest.TestCase):
    def test_insert_and_list_are_ordered_by_start_time(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Call").id
            later = _result("self", 20.0, 21.0, 22.0, "later", "mic")
            earlier = _result("remote", 10.0, 11.0, 12.0, "earlier", "monitor")

            repository.insert(later, dialog_id)
            repository.insert(earlier, dialog_id)
            rows = repository.list_utterances(dialog_id)
            repository.close()

        self.assertEqual(["earlier", "later"], [row.text for row in rows])
        self.assertEqual(["remote", "self"], [row.source for row in rows])
        self.assertEqual(["monitor", "mic"], [row.device_name for row in rows])
        self.assertEqual([dialog_id, dialog_id], [row.dialog_id for row in rows])
        self.assertEqual([1000, 1000], [row.duration_ms for row in rows])

    def test_old_database_without_device_name_is_migrated(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "old.sqlite3"
            conn = sqlite3.connect(path)
            conn.execute(
                """
                CREATE TABLE utterances (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL CHECK(source IN ('self', 'remote')),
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
            conn.execute(
                """
                INSERT INTO utterances (
                    source, started_at, ended_at, recognized_at,
                    language, language_probability, text, duration_ms
                )
                VALUES ('self', 1.0, 2.0, 3.0, 'en', 0.7, 'old row', 1000)
                """
            )
            conn.commit()
            conn.close()

            repository = TranscriptRepository(path)
            columns = {
                row["name"]
                for row in repository._conn.execute("PRAGMA table_info(utterances)").fetchall()
            }
            tables = {
                row["name"]
                for row in repository._conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            dialogs = repository.list_dialogs()
            repository.insert(
                _result("remote", 4.0, 5.0, 6.0, "new row", "monitor"),
                dialogs[0].id,
            )
            rows = repository.list_utterances(dialogs[0].id)
            repository.close()

        self.assertIn("dialog_id", columns)
        self.assertIn("speaker_id", columns)
        self.assertIn("app_metadata", tables)
        self.assertIn("dialog", tables)
        self.assertIn("speaker", tables)
        self.assertIn("speaker_voiceprint", tables)
        self.assertIn("utterance_voiceprint", tables)
        self.assertEqual(LEGACY_DIALOG_TITLE, dialogs[0].title)
        self.assertEqual([None, "monitor"], [row.device_name for row in rows])
        self.assertEqual(["old row", "new row"], [row.text for row in rows])

    def test_dialogs_filter_utterances_and_sort_by_activity(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            first_dialog = repository.create_dialog("First")
            second_dialog = repository.create_dialog("Second")
            repository.insert(
                _result("self", 1.0, 2.0, 3.0, "first dialog", "mic"),
                first_dialog.id,
            )
            repository.insert(
                _result("remote", 10.0, 11.0, 12.0, "second dialog", "monitor"),
                second_dialog.id,
            )

            first_rows = repository.list_utterances(first_dialog.id)
            second_rows = repository.list_utterances(second_dialog.id)
            dialogs = repository.list_dialogs()
            repository.close()

        self.assertEqual(["first dialog"], [row.text for row in first_rows])
        self.assertEqual(["second dialog"], [row.text for row in second_rows])
        self.assertEqual(["Second", "First"], [dialog.title for dialog in dialogs])
        self.assertEqual([1, 1], [dialog.utterance_count for dialog in dialogs])
        self.assertEqual([10.0, 1.0], [dialog.last_utterance_at for dialog in dialogs])

    def test_rename_dialog_updates_title(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog = repository.create_dialog("Old")

            renamed = repository.rename_dialog(dialog.id, "New")
            dialogs = repository.list_dialogs()
            repository.close()

        self.assertEqual("New", renamed.title)
        self.assertEqual(["New"], [row.title for row in dialogs])
        self.assertGreaterEqual(renamed.updated_at, dialog.updated_at)

    def test_delete_dialog_removes_rows_and_voiceprints(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            first_dialog = repository.create_dialog("First")
            second_dialog = repository.create_dialog("Second")
            first = repository.insert(
                TranscriptionResult(
                    source="remote",
                    started_at=1.0,
                    ended_at=2.0,
                    recognized_at=3.0,
                    language="en",
                    language_probability=0.9,
                    text="delete me",
                    device_name="monitor",
                    speaker_voiceprint=[1.0, 0.0],
                ),
                first_dialog.id,
            )
            repository.insert(
                _result("self", 4.0, 5.0, 6.0, "keep me", "mic"),
                second_dialog.id,
            )

            repository.delete_dialog(first_dialog.id)
            dialogs = repository.list_dialogs()
            second_rows = repository.list_utterances(second_dialog.id)
            utterance_voiceprints = repository._conn.execute(
                "SELECT COUNT(*) AS count FROM utterance_voiceprint WHERE utterance_id = ?",
                (first.id,),
            ).fetchone()["count"]
            speaker_voiceprints = repository._conn.execute(
                "SELECT COUNT(*) AS count FROM speaker_voiceprint WHERE source_utterance_id = ?",
                (first.id,),
            ).fetchone()["count"]
            repository.close()

        self.assertEqual(["Second"], [row.title for row in dialogs])
        self.assertEqual(["keep me"], [row.text for row in second_rows])
        self.assertEqual(0, utterance_voiceprints)
        self.assertEqual(0, speaker_voiceprints)

    def test_dialog_summary_versions_are_stored_and_deleted_with_dialog(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog = repository.create_dialog("Call")
            first = repository.insert_dialog_summary(
                dialog.id,
                "qwen3:4b-instruct-2507-q4_K_M",
                "Qwen3 4B Instruct",
                "summary_ru_v1",
                "first summary",
                10,
                created_at=1.0,
                completed_at=2.0,
            )
            second = repository.insert_dialog_summary(
                dialog.id,
                "qwen3:8b-q4_K_M",
                "Qwen3 8B",
                "summary_ru_v1",
                "second summary",
                12,
                created_at=3.0,
                completed_at=4.0,
            )

            summaries = repository.list_dialog_summaries(dialog.id)
            latest = repository.get_latest_dialog_summary(dialog.id)
            repository.delete_dialog(dialog.id)
            remaining = repository._conn.execute(
                "SELECT COUNT(*) AS count FROM dialog_summary"
            ).fetchone()["count"]
            repository.close()

        self.assertEqual([second.id, first.id], [row.id for row in summaries])
        self.assertIsNotNone(latest)
        self.assertEqual(second.id, latest.id)  # type: ignore[union-attr]
        self.assertEqual(0, remaining)

    def test_insert_rejects_missing_dialog(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            with self.assertRaises(ValueError):
                repository.insert(
                    _result("self", 1.0, 2.0, 3.0, "hello", "mic"),
                    dialog_id=999,
                )
            repository.close()

    def test_legacy_voiceprint_data_is_reset_once(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "legacy.sqlite3"
            conn = sqlite3.connect(path)
            conn.executescript(
                """
                CREATE TABLE speaker (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    display_name TEXT NOT NULL,
                    canonical_speaker_id INTEGER REFERENCES speaker(id),
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE speaker_voiceprint (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    speaker_id INTEGER NOT NULL REFERENCES speaker(id),
                    embedding_model TEXT NOT NULL,
                    embedding_version TEXT NOT NULL,
                    vector_json TEXT NOT NULL,
                    source_utterance_id INTEGER REFERENCES utterances(id),
                    created_at REAL NOT NULL
                );
                CREATE TABLE utterances (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL CHECK(source IN ('self', 'remote')),
                    device_name TEXT,
                    speaker_id INTEGER REFERENCES speaker(id),
                    started_at REAL NOT NULL,
                    ended_at REAL NOT NULL,
                    recognized_at REAL NOT NULL,
                    language TEXT,
                    language_probability REAL,
                    text TEXT NOT NULL,
                    duration_ms INTEGER NOT NULL
                );
                INSERT INTO speaker (
                    id, display_name, canonical_speaker_id, created_at, updated_at
                )
                VALUES (1, 'Алексей', NULL, 1.0, 1.0);
                INSERT INTO utterances (
                    id, source, device_name, speaker_id, started_at, ended_at,
                    recognized_at, language, language_probability, text, duration_ms
                )
                VALUES (1, 'remote', 'monitor', 1, 1.0, 2.0, 3.0, 'ru', 0.8, 'old text', 1000);
                """
            )
            conn.execute(
                """
                INSERT INTO speaker_voiceprint (
                    speaker_id, embedding_model, embedding_version, vector_json,
                    source_utterance_id, created_at
                )
                VALUES (1, 'local_fft_bands', '1', ?, 1, 1.0)
                """,
                (json.dumps([1.0, 0.0]),),
            )
            conn.commit()
            conn.close()

            repository = TranscriptRepository(path)
            dialogs_after_reset = repository.list_dialogs()
            legacy_dialog_id = dialogs_after_reset[0].id
            rows_after_reset = repository.list_utterances(legacy_dialog_id)
            speakers_after_reset = repository.list_speakers()
            voiceprint_count = repository._conn.execute(
                "SELECT COUNT(*) AS count FROM speaker_voiceprint"
            ).fetchone()["count"]
            marker = repository._conn.execute(
                "SELECT value FROM app_metadata WHERE key = 'voiceprint_schema_version'"
            ).fetchone()["value"]
            new_row = repository.insert(
                TranscriptionResult(
                    source="remote",
                    started_at=4.0,
                    ended_at=5.0,
                    recognized_at=6.0,
                    language="en",
                    language_probability=0.9,
                    text="new text",
                    device_name="monitor",
                    speaker_voiceprint=[1.0, 0.0],
                ),
                legacy_dialog_id,
            )
            repository.close()

            reopened = TranscriptRepository(path)
            speakers_after_reopen = reopened.list_speakers()
            rows_after_reopen = reopened.list_utterances(legacy_dialog_id)
            reopened.close()

        self.assertEqual(LEGACY_DIALOG_TITLE, dialogs_after_reset[0].title)
        self.assertEqual(["old text"], [row.text for row in rows_after_reset])
        self.assertIsNone(rows_after_reset[0].speaker_id)
        self.assertEqual([], speakers_after_reset)
        self.assertEqual(0, voiceprint_count)
        self.assertEqual("2", marker)
        self.assertEqual(1, new_row.speaker_id)
        self.assertEqual(1, len(speakers_after_reopen))
        self.assertEqual([None, 1], [row.speaker_id for row in rows_after_reopen])

    def test_confirmed_voiceprints_are_copied_to_utterance_voiceprints(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "v2.sqlite3"
            conn = sqlite3.connect(path)
            conn.executescript(
                """
                CREATE TABLE app_metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE speaker (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    display_name TEXT NOT NULL,
                    canonical_speaker_id INTEGER REFERENCES speaker(id),
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE speaker_voiceprint (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    speaker_id INTEGER NOT NULL REFERENCES speaker(id),
                    embedding_model TEXT NOT NULL,
                    embedding_version TEXT NOT NULL,
                    vector_json TEXT NOT NULL,
                    source_utterance_id INTEGER REFERENCES utterances(id),
                    created_at REAL NOT NULL
                );
                CREATE TABLE utterances (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL CHECK(source IN ('self', 'remote')),
                    device_name TEXT,
                    speaker_id INTEGER REFERENCES speaker(id),
                    started_at REAL NOT NULL,
                    ended_at REAL NOT NULL,
                    recognized_at REAL NOT NULL,
                    language TEXT,
                    language_probability REAL,
                    text TEXT NOT NULL,
                    duration_ms INTEGER NOT NULL
                );
                INSERT INTO app_metadata (key, value, updated_at)
                VALUES ('voiceprint_schema_version', '2', 1.0);
                INSERT INTO speaker (
                    id, display_name, canonical_speaker_id, created_at, updated_at
                )
                VALUES (1, 'Собеседник_1', NULL, 1.0, 1.0);
                INSERT INTO utterances (
                    id, source, device_name, speaker_id, started_at, ended_at,
                    recognized_at, language, language_probability, text, duration_ms
                )
                VALUES (1, 'remote', 'monitor', 1, 1.0, 2.0, 3.0, 'ru', 0.8, 'old text', 1000);
                """
            )
            conn.execute(
                """
                INSERT INTO speaker_voiceprint (
                    speaker_id, embedding_model, embedding_version, vector_json,
                    source_utterance_id, created_at
                )
                VALUES (1, ?, ?, ?, 1, 1.0)
                """,
                (EMBEDDING_MODEL, EMBEDDING_VERSION, json.dumps([1.0, 0.0])),
            )
            conn.commit()
            conn.close()

            repository = TranscriptRepository(path)
            voiceprint_count = repository._conn.execute(
                "SELECT COUNT(*) AS count FROM utterance_voiceprint"
            ).fetchone()["count"]
            rows = repository.list_utterances(repository.list_dialogs()[0].id)
            repository.close()

        self.assertEqual(1, voiceprint_count)
        self.assertEqual(1, rows[0].speaker_id)

    def test_self_utterance_does_not_create_speaker(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Call").id
            row = repository.insert(
                TranscriptionResult(
                    source="self",
                    started_at=1.0,
                    ended_at=2.0,
                    recognized_at=3.0,
                    language="en",
                    language_probability=0.9,
                    text="hello",
                    device_name="mic",
                    speaker_voiceprint=[1.0, 0.0],
                ),
                dialog_id,
            )
            speakers = repository.list_speakers()
            repository.close()

        self.assertIsNone(row.speaker_id)
        self.assertIsNone(row.speaker_display_name)
        self.assertEqual([], speakers)

    def test_remote_voiceprints_create_and_reuse_speakers(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Call").id
            first = repository.insert(
                TranscriptionResult(
                    source="remote",
                    started_at=1.0,
                    ended_at=2.0,
                    recognized_at=3.0,
                    language="en",
                    language_probability=0.9,
                    text="first",
                    device_name="monitor",
                    speaker_voiceprint=[1.0, 0.0],
                ),
                dialog_id,
            )
            second = repository.insert(
                TranscriptionResult(
                    source="remote",
                    started_at=4.0,
                    ended_at=5.0,
                    recognized_at=6.0,
                    language="en",
                    language_probability=0.9,
                    text="second",
                    device_name="monitor",
                    speaker_voiceprint=[0.999, 0.001],
                ),
                dialog_id,
            )
            third = repository.insert(
                TranscriptionResult(
                    source="remote",
                    started_at=7.0,
                    ended_at=8.0,
                    recognized_at=9.0,
                    language="en",
                    language_probability=0.9,
                    text="third",
                    device_name="monitor",
                    speaker_voiceprint=[0.0, 1.0],
                ),
                dialog_id,
            )
            speakers = repository.list_speakers()
            repository.close()

        self.assertEqual(first.speaker_id, second.speaker_id)
        self.assertNotEqual(first.speaker_id, third.speaker_id)
        self.assertEqual(2, len(speakers))
        self.assertEqual(f"Собеседник_{first.speaker_id}", first.speaker_display_name)

    def test_delete_speaker_label_keeps_text_and_utterance_voiceprint(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Call").id
            row = repository.insert(
                TranscriptionResult(
                    source="remote",
                    started_at=1.0,
                    ended_at=2.0,
                    recognized_at=3.0,
                    language="en",
                    language_probability=0.9,
                    text="speaker text",
                    device_name="monitor",
                    speaker_voiceprint=[1.0, 0.0],
                ),
                dialog_id,
            )

            repository.delete_speaker_label(row.speaker_id)
            rows = repository.list_utterances(dialog_id)
            speakers = repository.list_speakers()
            utterance_voiceprints = repository._conn.execute(
                "SELECT COUNT(*) AS count FROM utterance_voiceprint WHERE utterance_id = ?",
                (row.id,),
            ).fetchone()["count"]
            speaker_voiceprints = repository._conn.execute(
                "SELECT COUNT(*) AS count FROM speaker_voiceprint"
            ).fetchone()["count"]
            repository.close()

        self.assertEqual(["speaker text"], [utterance.text for utterance in rows])
        self.assertIsNone(rows[0].speaker_id)
        self.assertEqual([], speakers)
        self.assertEqual(1, utterance_voiceprints)
        self.assertEqual(0, speaker_voiceprints)

    def test_media_results_assign_stable_clusters_without_fragmenting(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Imported").id
            results = []
            vectors = {
                1: [1.0, 0.0],
                2: [0.0, 1.0],
                3: [-1.0, 0.0],
            }
            for cluster_id, vector in vectors.items():
                for index in range(10):
                    started_at = cluster_id * 100 + index
                    results.append(
                        TranscriptionResult(
                            source="remote",
                            started_at=started_at,
                            ended_at=started_at + 1.0,
                            recognized_at=started_at + 2.0,
                            language="ru",
                            language_probability=0.9,
                            text=f"cluster {cluster_id} phrase {index}",
                            device_name="media:call.mp4",
                            speaker_voiceprint=vector,
                            local_cluster_id=cluster_id,
                        )
                    )

            rows = repository.insert_media_results(results, dialog_id)
            speakers = repository.list_speakers()
            repository.close()

        speaker_ids = {row.speaker_id for row in rows if row.speaker_id is not None}
        self.assertEqual(3, len(speaker_ids))
        self.assertEqual(3, len(speakers))
        self.assertEqual(30, len(rows))

    def test_media_single_uncertain_cluster_does_not_create_speaker(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Imported").id
            rows = repository.insert_media_results(
                [
                    TranscriptionResult(
                        source="remote",
                        started_at=1.0,
                        ended_at=2.0,
                        recognized_at=3.0,
                        language="ru",
                        language_probability=0.9,
                        text="too short",
                        device_name="media:call.mp4",
                        speaker_voiceprint=[1.0, 0.0],
                        local_cluster_id=1,
                    )
                ],
                dialog_id,
            )
            speakers = repository.list_speakers()
            repository.close()

        self.assertIsNone(rows[0].speaker_id)
        self.assertEqual([], speakers)

    def test_streaming_insert_with_uncertain_speaker_does_not_create_speaker(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Live").id
            row = repository.insert_assigned_result(
                TranscriptionResult(
                    source="remote",
                    started_at=1.0,
                    ended_at=2.0,
                    recognized_at=3.0,
                    language="ru",
                    language_probability=0.9,
                    text="uncertain",
                    device_name="monitor",
                    speaker_voiceprint=[1.0, 0.0],
                    local_cluster_id=1,
                ),
                dialog_id,
                speaker_id=None,
            )
            speakers = repository.list_speakers()
            utterance_voiceprints = repository._conn.execute(
                "SELECT COUNT(*) AS count FROM utterance_voiceprint"
            ).fetchone()["count"]
            speaker_voiceprints = repository._conn.execute(
                "SELECT COUNT(*) AS count FROM speaker_voiceprint"
            ).fetchone()["count"]
            repository.close()

        self.assertIsNone(row.speaker_id)
        self.assertEqual([], speakers)
        self.assertEqual(1, utterance_voiceprints)
        self.assertEqual(0, speaker_voiceprints)

    def test_existing_speaker_beats_singleton_margin_noise(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Imported").id
            stable_rows = repository.insert_media_results(
                [
                    TranscriptionResult(
                        source="remote",
                        started_at=float(index),
                        ended_at=float(index) + 1.0,
                        recognized_at=float(index) + 2.0,
                        language="ru",
                        language_probability=0.9,
                        text=f"stable {index}",
                        device_name="media:call.mp4",
                        speaker_voiceprint=[1.0, 0.0],
                        local_cluster_id=1,
                    )
                    for index in range(3)
                ],
                dialog_id,
            )
            stable_speaker_id = stable_rows[0].speaker_id
            with repository._lock, repository._conn:
                singleton_id = repository._create_speaker_locked()
                repository._insert_result_locked(
                    TranscriptionResult(
                        source="remote",
                        started_at=20.0,
                        ended_at=21.0,
                        recognized_at=22.0,
                        language="ru",
                        language_probability=0.9,
                        text="singleton",
                        device_name="media:other.mp4",
                        speaker_voiceprint=[0.999, 0.001],
                    ),
                    dialog_id,
                    speaker_id=singleton_id,
                )
            matched = repository.insert_media_results(
                [
                    TranscriptionResult(
                        source="remote",
                        started_at=30.0,
                        ended_at=31.0,
                        recognized_at=32.0,
                        language="ru",
                        language_probability=0.9,
                        text="future",
                        device_name="media:call.mp4",
                        speaker_voiceprint=[1.0, 0.0],
                        local_cluster_id=2,
                    )
                    for _ in range(3)
                ],
                dialog_id,
            )[0]
            repository.close()

        self.assertEqual(stable_speaker_id, matched.speaker_id)

    def test_global_exact_default_speaker_beats_unrelated_renamed_speaker(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            original_dialog = repository.create_dialog("Original").id
            target_rows = repository.insert_media_results(
                [
                    TranscriptionResult(
                        source="remote",
                        started_at=float(index),
                        ended_at=float(index) + 1.0,
                        recognized_at=float(index) + 2.0,
                        language="ru",
                        language_probability=0.9,
                        text=f"target {index}",
                        speaker_voiceprint=[1.0, 0.0],
                        local_cluster_id=1,
                    )
                    for index in range(3)
                ],
                original_dialog,
            )
            target_id = target_rows[0].speaker_id
            other_rows = repository.insert_media_results(
                [
                    TranscriptionResult(
                        source="remote",
                        started_at=10.0 + index,
                        ended_at=11.0 + index,
                        recognized_at=12.0 + index,
                        language="ru",
                        language_probability=0.9,
                        text=f"other {index}",
                        speaker_voiceprint=[0.0, 1.0],
                        local_cluster_id=2,
                    )
                    for index in range(3)
                ],
                original_dialog,
            )
            repository.rename_speaker(other_rows[0].speaker_id, "Алексей")
            new_dialog = repository.create_dialog("New call").id

            plan = repository.plan_speaker_clusters(
                [
                    TranscriptionResult(
                        source="remote",
                        started_at=20.0 + index,
                        ended_at=21.0 + index,
                        recognized_at=0.0,
                        language=None,
                        language_probability=None,
                        text="",
                        speaker_voiceprint=[1.0, 0.0],
                        local_cluster_id=7,
                    )
                    for index in range(3)
                ],
                dialog_id=new_dialog,
            )
            repository.close()

        self.assertEqual(target_id, plan.assignments[7])
        self.assertEqual(frozenset(), plan.provisional_cluster_ids)

    def test_cluster_plan_defers_new_speaker_until_text_exists(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Call").id
            plan = repository.plan_speaker_clusters(
                [
                    TranscriptionResult(
                        source="remote",
                        started_at=float(index),
                        ended_at=float(index) + 2.1,
                        recognized_at=0.0,
                        language=None,
                        language_probability=None,
                        text="",
                        speaker_voiceprint=[1.0, 0.0],
                        local_cluster_id=3,
                    )
                    for index in range(3)
                ],
                dialog_id=dialog_id,
            )
            speakers_before = repository.list_speakers()
            speaker_id = repository.create_speaker()
            repository.insert_assigned_result(
                TranscriptionResult(
                    source="remote",
                    started_at=1.0,
                    ended_at=3.1,
                    recognized_at=4.0,
                    language="ru",
                    language_probability=0.9,
                    text="recognized",
                    speaker_voiceprint=[1.0, 0.0],
                    local_cluster_id=3,
                    voiceprint_quality={"is_confident_voiceprint": True},
                ),
                dialog_id,
                speaker_id,
                run_repairs=False,
            )
            speakers_after = repository.list_speakers()
            repository.close()

        self.assertEqual([], speakers_before)
        self.assertEqual(frozenset({3}), plan.provisional_cluster_ids)
        self.assertEqual(1, len(speakers_after))

    def test_media_plan_keeps_viable_short_neural_cluster(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Call").id
            results = [
                    TranscriptionResult(
                        source="remote",
                        started_at=0.0,
                        ended_at=1.7,
                        recognized_at=0.0,
                        language=None,
                        language_probability=None,
                        text="",
                        clustering_voiceprint=[1.0, 0.0, 0.0],
                        local_cluster_id=3,
                        voiceprint_quality={
                            "is_confident_voiceprint": False,
                            "voiceprint_window_count": 2,
                            "speech_duration": 1.7,
                        },
                    ),
                    TranscriptionResult(
                        source="remote",
                        started_at=2.0,
                        ended_at=2.5,
                        recognized_at=0.0,
                        language=None,
                        language_probability=None,
                        text="",
                        clustering_voiceprint=[0.0, 1.0, 0.0],
                        local_cluster_id=4,
                        voiceprint_quality={
                            "is_confident_voiceprint": False,
                            "voiceprint_window_count": 1,
                            "speech_duration": 0.5,
                        },
                    ),
                ]
            live_plan = repository.plan_speaker_clusters(
                results,
                dialog_id=dialog_id,
            )
            plan = repository.plan_speaker_clusters(
                results,
                dialog_id=dialog_id,
                allow_short_neural_clusters=True,
            )
            repository.close()

        self.assertEqual(frozenset(), live_plan.provisional_cluster_ids)
        self.assertEqual(frozenset({3}), plan.provisional_cluster_ids)
        self.assertIsNone(plan.assignments[4])

    def test_neural_voiceprint_is_reused_across_dialogs_with_v2_bridge(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            first_dialog = repository.create_dialog("First").id
            first_rows = repository.insert_media_results(
                [
                    TranscriptionResult(
                        source="remote",
                        started_at=float(index),
                        ended_at=float(index) + 2.0,
                        recognized_at=float(index) + 3.0,
                        language="ru",
                        language_probability=0.9,
                        text=f"first {index}",
                        speaker_voiceprint=[1.0, 0.0],
                        clustering_voiceprint=[0.0, 0.0, 1.0],
                        local_cluster_id=1,
                        voiceprint_quality={"is_confident_voiceprint": True},
                    )
                    for index in range(3)
                ],
                first_dialog,
            )
            known_speaker_id = first_rows[0].speaker_id
            second_dialog = repository.create_dialog("Second").id
            plan = repository.plan_speaker_clusters(
                [
                    TranscriptionResult(
                        source="remote",
                        started_at=20.0 + index,
                        ended_at=22.0 + index,
                        recognized_at=0.0,
                        language=None,
                        language_probability=None,
                        text="",
                        # Deliberately changed legacy vector: neural identity
                        # must win after the first dialog enrolled it.
                        speaker_voiceprint=[0.0, 1.0],
                        clustering_voiceprint=[0.0, 0.0, 1.0],
                        local_cluster_id=9,
                    )
                    for index in range(3)
                ],
                dialog_id=second_dialog,
            )
            neural_rows = repository._conn.execute(
                """
                SELECT COUNT(*) AS count
                FROM speaker_voiceprint
                WHERE embedding_model = 'wespeaker_voxceleb_resnet34_lm'
                """
            ).fetchone()["count"]
            repository.close()

        self.assertEqual(known_speaker_id, plan.assignments[9])
        self.assertEqual(3, neural_rows)

    def test_repair_speaker_duplicates_merges_default_speakers_only(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Imported").id

            def seed_speaker(
                name: str | None,
                vector: list[float],
                started_at: float,
                count: int = 3,
                with_neural: bool = True,
            ) -> int:
                with repository._conn:
                    cursor = repository._conn.execute(
                        """
                        INSERT INTO speaker (
                            display_name, canonical_speaker_id, created_at, updated_at
                        )
                        VALUES ('pending', NULL, 1.0, 1.0)
                        """
                    )
                    speaker_id = int(cursor.lastrowid)
                    display_name = name or f"Собеседник_{speaker_id}"
                    repository._conn.execute(
                        "UPDATE speaker SET display_name = ? WHERE id = ?",
                        (display_name, speaker_id),
                    )
                    for index in range(count):
                        utterance_cursor = repository._conn.execute(
                            """
                            INSERT INTO utterances (
                                source, dialog_id, device_name, speaker_id,
                                started_at, ended_at, recognized_at,
                                language, language_probability, text, duration_ms
                            )
                            VALUES (
                                'remote', ?, 'media:test.mp4', ?,
                                ?, ?, ?, 'ru', 0.9, ?, 1000
                            )
                            """,
                            (
                                dialog_id,
                                speaker_id,
                                started_at + index,
                                started_at + index + 1.0,
                                started_at + index + 2.0,
                                f"{display_name} {index}",
                            ),
                        )
                        repository._conn.execute(
                            """
                            INSERT INTO speaker_voiceprint (
                                speaker_id, embedding_model, embedding_version,
                                vector_json, source_utterance_id, created_at
                            )
                            VALUES (?, ?, ?, ?, ?, 1.0)
                            """,
                            (
                                speaker_id,
                                EMBEDDING_MODEL,
                                EMBEDDING_VERSION,
                                json.dumps(vector),
                                int(utterance_cursor.lastrowid),
                            ),
                        )
                        if with_neural:
                            repository._conn.execute(
                                """
                                INSERT INTO speaker_voiceprint (
                                    speaker_id, embedding_model, embedding_version,
                                    vector_json, source_utterance_id, created_at
                                )
                                VALUES (?, ?, ?, ?, ?, 1.0)
                                """,
                                (
                                    speaker_id,
                                    WESPEAKER_EMBEDDING_MODEL,
                                    WESPEAKER_EMBEDDING_VERSION,
                                    json.dumps(vector),
                                    int(utterance_cursor.lastrowid),
                                ),
                            )
                return speaker_id

            first_speaker_id = seed_speaker(None, [1.0, 0.0], 1.0)
            second_speaker_id = seed_speaker(None, [0.999, 0.001], 10.0)
            merged_count = repository.repair_speaker_duplicates()
            second_canonical = repository.resolve_canonical_speaker_id(second_speaker_id)

            renamed_speaker_id = seed_speaker("Алексей", [0.0, 1.0], 30.0)
            duplicate_renamed_speaker_id = seed_speaker(None, [0.001, 0.999], 40.0)
            repository.repair_speaker_duplicates()
            duplicate_canonical = repository.resolve_canonical_speaker_id(
                duplicate_renamed_speaker_id
            )
            repository.close()

        self.assertGreaterEqual(merged_count, 1)
        self.assertEqual(first_speaker_id, second_canonical)
        self.assertNotEqual(renamed_speaker_id, duplicate_canonical)

    def test_duplicate_repair_requires_neural_evidence_for_both_speakers(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            first_id = repository.create_speaker()
            second_id = repository.create_speaker()
            with repository._conn:
                for speaker_id in (first_id, second_id):
                    repository._conn.execute(
                        """
                        INSERT INTO speaker_voiceprint (
                            speaker_id, embedding_model, embedding_version,
                            vector_json, source_utterance_id, created_at
                        )
                        VALUES (?, ?, ?, ?, NULL, 1.0)
                        """,
                        (
                            speaker_id,
                            EMBEDDING_MODEL,
                            EMBEDDING_VERSION,
                            json.dumps([1.0, 0.0]),
                        ),
                    )
                repository._conn.execute(
                    """
                    INSERT INTO speaker_voiceprint (
                        speaker_id, embedding_model, embedding_version,
                        vector_json, source_utterance_id, created_at
                    )
                    VALUES (?, ?, ?, ?, NULL, 1.0)
                    """,
                    (
                        first_id,
                        WESPEAKER_EMBEDDING_MODEL,
                        WESPEAKER_EMBEDDING_VERSION,
                        json.dumps([1.0, 0.0, 0.0]),
                    ),
                )

            merged = repository.repair_speaker_duplicates()
            second_canonical = repository.resolve_canonical_speaker_id(second_id)
            repository.close()

        self.assertEqual(0, merged)
        self.assertEqual(second_id, second_canonical)

    def test_neural_profiles_prevent_false_v2_duplicate_merge(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Call").id
            first_id = repository.create_speaker()
            second_id = repository.create_speaker()
            for index, (speaker_id, legacy, neural) in enumerate(
                (
                    (first_id, [1.0, 0.0], [1.0, 0.0, 0.0]),
                    (second_id, [0.999, 0.001], [0.0, 1.0, 0.0]),
                )
            ):
                repository.insert_assigned_result(
                    TranscriptionResult(
                        source="remote",
                        started_at=float(index),
                        ended_at=float(index) + 2.0,
                        recognized_at=5.0,
                        language="ru",
                        language_probability=0.9,
                        text=f"speaker {index}",
                        speaker_voiceprint=legacy,
                        clustering_voiceprint=neural,
                        voiceprint_quality={"is_confident_voiceprint": True},
                    ),
                    dialog_id,
                    speaker_id,
                    run_repairs=False,
                )

            merged = repository.repair_speaker_duplicates()
            first_canonical = repository.resolve_canonical_speaker_id(first_id)
            second_canonical = repository.resolve_canonical_speaker_id(second_id)
            repository.close()

        self.assertEqual(0, merged)
        self.assertNotEqual(first_canonical, second_canonical)

    def test_short_unknown_between_same_speaker_is_context_assigned(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Call").id
            speaker_rows = repository.insert_media_results(
                [
                    TranscriptionResult(
                        source="remote",
                        started_at=1.0 + index,
                        ended_at=1.5 + index,
                        recognized_at=2.0 + index,
                        language="ru",
                        language_probability=0.9,
                        text=f"known {index}",
                        device_name="media:call.mp4",
                        speaker_voiceprint=[1.0, 0.0],
                        local_cluster_id=1,
                    )
                    for index in range(3)
                ],
                dialog_id,
            )
            speaker_id = speaker_rows[0].speaker_id
            repository.insert_assigned_result(
                TranscriptionResult(
                    source="remote",
                    started_at=4.1,
                    ended_at=4.9,
                    recognized_at=5.0,
                    language="ru",
                    language_probability=0.9,
                    text="short",
                    device_name="media:call.mp4",
                ),
                dialog_id,
                speaker_id=None,
            )
            repository.insert_assigned_result(
                TranscriptionResult(
                    source="remote",
                    started_at=5.2,
                    ended_at=5.8,
                    recognized_at=6.0,
                    language="ru",
                    language_probability=0.9,
                    text="known after",
                    device_name="media:call.mp4",
                    speaker_voiceprint=[1.0, 0.0],
                ),
                dialog_id,
                speaker_id=speaker_id,
            )
            rows = repository.list_utterances(dialog_id)
            repository.close()

        short = [row for row in rows if row.text == "short"][0]
        self.assertEqual(speaker_id, short.speaker_id)

    def test_short_unknown_after_previous_speaker_is_context_assigned(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Call").id
            speaker_rows = repository.insert_media_results(
                [
                    TranscriptionResult(
                        source="remote",
                        started_at=1.0 + index,
                        ended_at=1.5 + index,
                        recognized_at=2.0 + index,
                        language="ru",
                        language_probability=0.9,
                        text=f"known {index}",
                        device_name="media:call.mp4",
                        speaker_voiceprint=[1.0, 0.0],
                        local_cluster_id=1,
                    )
                    for index in range(3)
                ],
                dialog_id,
            )
            speaker_id = speaker_rows[0].speaker_id
            repository.insert_assigned_result(
                TranscriptionResult(
                    source="remote",
                    started_at=4.1,
                    ended_at=4.9,
                    recognized_at=5.0,
                    language="ru",
                    language_probability=0.9,
                    text="short after",
                    device_name="media:call.mp4",
                ),
                dialog_id,
                speaker_id=None,
            )
            rows = repository.list_utterances(dialog_id)
            repository.close()

        short = [row for row in rows if row.text == "short after"][0]
        self.assertEqual(speaker_id, short.speaker_id)

    def test_context_does_not_absorb_or_promote_weak_voiceprint(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Call").id
            known = repository.insert_media_results(
                [
                    TranscriptionResult(
                        source="remote",
                        started_at=float(index),
                        ended_at=float(index) + 1.0,
                        recognized_at=5.0 + index,
                        language="ru",
                        language_probability=0.9,
                        text=f"known {index}",
                        speaker_voiceprint=[1.0, 0.0],
                        local_cluster_id=1,
                    )
                    for index in range(3)
                ],
                dialog_id,
            )[0]
            unknown = repository.insert_assigned_result(
                TranscriptionResult(
                    source="remote",
                    started_at=3.1,
                    ended_at=3.8,
                    recognized_at=6.0,
                    language="ru",
                    language_probability=0.9,
                    text="weak context",
                    speaker_voiceprint=[0.8, 0.6],
                    voiceprint_quality={"is_confident_voiceprint": False},
                ),
                dialog_id,
                speaker_id=None,
                run_repairs=False,
            )
            self.assertIsNone(unknown.speaker_id)
            repository.finalize_dialog_speakers(dialog_id)
            repaired = [
                row
                for row in repository.list_utterances(dialog_id)
                if row.id == unknown.id
            ][0]
            promoted = repository._conn.execute(
                "SELECT COUNT(*) AS count FROM speaker_voiceprint WHERE source_utterance_id = ?",
                (unknown.id,),
            ).fetchone()["count"]
            repository.close()

        self.assertIsNotNone(known.speaker_id)
        self.assertIsNone(repaired.speaker_id)
        self.assertEqual(0, promoted)

    def test_single_known_speaker_does_not_absorb_orthogonal_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Call").id
            known = repository.insert_media_results(
                [
                    TranscriptionResult(
                        source="remote",
                        started_at=float(index),
                        ended_at=float(index) + 1.0,
                        recognized_at=5.0 + index,
                        language="en",
                        language_probability=0.9,
                        text=f"known {index}",
                        speaker_voiceprint=[1.0, 0.0],
                        local_cluster_id=1,
                    )
                    for index in range(3)
                ],
                dialog_id,
            )[0]
            unknown = repository.insert_assigned_result(
                TranscriptionResult(
                    source="remote",
                    started_at=3.1,
                    ended_at=4.1,
                    recognized_at=5.0,
                    language="en",
                    language_probability=0.9,
                    text="different voice",
                    speaker_voiceprint=[0.0, 1.0],
                    voiceprint_quality={"is_confident_voiceprint": False},
                ),
                dialog_id,
                speaker_id=None,
                run_repairs=False,
            )
            repository.finalize_dialog_speakers(dialog_id)
            repaired = next(
                row
                for row in repository.list_utterances(dialog_id)
                if row.id == unknown.id
            )
            repository.close()

        self.assertIsNotNone(known.speaker_id)
        self.assertIsNone(repaired.speaker_id)

    def test_context_does_not_absorb_neural_only_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Call").id
            known = repository.insert_media_results(
                [
                    TranscriptionResult(
                        source="remote",
                        started_at=float(index),
                        ended_at=float(index) + 1.0,
                        recognized_at=5.0 + index,
                        language="en",
                        language_probability=0.9,
                        text=f"known {index}",
                        clustering_voiceprint=[1.0, 0.0, 0.0],
                        local_cluster_id=1,
                        voiceprint_quality={"is_confident_voiceprint": True},
                    )
                    for index in range(3)
                ],
                dialog_id,
            )[0]
            unknown = repository.insert_assigned_result(
                TranscriptionResult(
                    source="remote",
                    started_at=3.1,
                    ended_at=4.1,
                    recognized_at=5.0,
                    language="en",
                    language_probability=0.9,
                    text="different neural voice",
                    clustering_voiceprint=[0.0, 1.0, 0.0],
                    voiceprint_quality={"is_confident_voiceprint": False},
                ),
                dialog_id,
                speaker_id=None,
                run_repairs=False,
            )
            repository.finalize_dialog_speakers(dialog_id)
            repaired = next(
                row
                for row in repository.list_utterances(dialog_id)
                if row.id == unknown.id
            )
            repository.close()

        self.assertIsNotNone(known.speaker_id)
        self.assertIsNone(repaired.speaker_id)

    def test_context_assignment_block_survives_insert_and_finalize(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Call").id
            known = repository.insert_media_results(
                [
                    TranscriptionResult(
                        source="remote",
                        started_at=float(index),
                        ended_at=float(index) + 1.0,
                        recognized_at=5.0 + index,
                        language="en",
                        language_probability=0.9,
                        text=f"known {index}",
                        clustering_voiceprint=[1.0, 0.0, 0.0],
                        local_cluster_id=1,
                        voiceprint_quality={"is_confident_voiceprint": True},
                    )
                    for index in range(3)
                ],
                dialog_id,
            )[0]
            unknown = repository.insert_assigned_result(
                TranscriptionResult(
                    source="remote",
                    started_at=3.1,
                    ended_at=3.8,
                    recognized_at=6.0,
                    language="en",
                    language_probability=0.9,
                    text="unattributed whisper word",
                    allow_context_speaker_assignment=False,
                ),
                dialog_id,
                speaker_id=None,
                run_repairs=False,
            )
            persisted_flag = repository._conn.execute(
                "SELECT allow_context_speaker_assignment FROM utterances WHERE id = ?",
                (unknown.id,),
            ).fetchone()["allow_context_speaker_assignment"]
            repository.finalize_dialog_speakers(dialog_id)
            repaired = next(
                row
                for row in repository.list_utterances(dialog_id)
                if row.id == unknown.id
            )
            repository.close()

        self.assertIsNotNone(known.speaker_id)
        self.assertEqual(0, persisted_flag)
        self.assertIsNone(repaired.speaker_id)

    def test_short_unknown_with_strong_other_voiceprint_stays_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            target_dialog_id = repository.create_dialog("Call").id
            other_dialog_id = repository.create_dialog("Other").id
            repository.insert_media_results(
                [
                    TranscriptionResult(
                        source="remote",
                        started_at=1.0 + index,
                        ended_at=1.5 + index,
                        recognized_at=2.0 + index,
                        language="ru",
                        language_probability=0.9,
                        text=f"speaker a {index}",
                        device_name="media:call.mp4",
                        speaker_voiceprint=[1.0, 0.0],
                        local_cluster_id=1,
                    )
                    for index in range(3)
                ],
                target_dialog_id,
            )
            repository.insert_media_results(
                [
                    TranscriptionResult(
                        source="remote",
                        started_at=10.0 + index,
                        ended_at=10.5 + index,
                        recognized_at=11.0 + index,
                        language="ru",
                        language_probability=0.9,
                        text=f"speaker b {index}",
                        device_name="media:other.mp4",
                        speaker_voiceprint=[0.0, 1.0],
                        local_cluster_id=2,
                    )
                    for index in range(3)
                ],
                other_dialog_id,
            )
            repository.insert_assigned_result(
                TranscriptionResult(
                    source="remote",
                    started_at=4.1,
                    ended_at=4.9,
                    recognized_at=5.0,
                    language="ru",
                    language_probability=0.9,
                    text="strong other",
                    device_name="media:call.mp4",
                    speaker_voiceprint=[0.0, 1.0],
                ),
                target_dialog_id,
                speaker_id=None,
            )
            rows = repository.list_utterances(target_dialog_id)
            scores = repository.score_voiceprint_against_speakers([0.0, 1.0])
            repository.close()

        short = [row for row in rows if row.text == "strong other"][0]
        self.assertIsNone(short.speaker_id)
        self.assertTrue(scores)
        self.assertGreaterEqual(scores[0][1], 0.99)

    def test_residual_confident_unknown_prefers_current_dialog_speaker(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Call").id
            other_dialog_id = repository.create_dialog("Other").id
            current_rows = repository.insert_media_results(
                [
                    TranscriptionResult(
                        source="remote",
                        started_at=1.0 + index,
                        ended_at=1.5 + index,
                        recognized_at=2.0 + index,
                        language="ru",
                        language_probability=0.9,
                        text=f"current {index}",
                        device_name="media:call.mp4",
                        speaker_voiceprint=[1.0, 0.0],
                        local_cluster_id=1,
                    )
                    for index in range(3)
                ],
                dialog_id,
            )
            current_speaker_id = current_rows[0].speaker_id
            repository.insert_media_results(
                [
                    TranscriptionResult(
                        source="remote",
                        started_at=20.0 + index,
                        ended_at=20.5 + index,
                        recognized_at=21.0 + index,
                        language="ru",
                        language_probability=0.9,
                        text=f"close global {index}",
                        device_name="media:other.mp4",
                        speaker_voiceprint=[0.999, 0.001],
                        local_cluster_id=2,
                    )
                    for index in range(3)
                ],
                other_dialog_id,
            )
            unknown = repository.insert_assigned_result(
                TranscriptionResult(
                    source="remote",
                    started_at=5.0,
                    ended_at=10.0,
                    recognized_at=11.0,
                    language="ru",
                    language_probability=0.9,
                    text="confident residual",
                    device_name="media:call.mp4",
                    speaker_voiceprint=[1.0, 0.0],
                    voiceprint_quality={
                        "is_confident_voiceprint": True,
                        "voiceprint_window_count": 3,
                    },
                ),
                dialog_id,
                speaker_id=None,
            )
            rows = repository.assign_residual_unknown_speakers(dialog_id)
            scores = repository.score_voiceprint_against_speakers(
                [1.0, 0.0],
                dialog_id=dialog_id,
            )
            repository.close()

        repaired = [row for row in rows if row.id == unknown.id][0]
        self.assertEqual(current_speaker_id, repaired.speaker_id)
        self.assertEqual(current_speaker_id, scores[0][0])

    def test_residual_weak_unknown_uses_dominant_neighbor_context(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Call").id
            speaker_rows = repository.insert_media_results(
                [
                    TranscriptionResult(
                        source="remote",
                        started_at=1.0 + index,
                        ended_at=1.5 + index,
                        recognized_at=2.0 + index,
                        language="ru",
                        language_probability=0.9,
                        text=f"known {index}",
                        device_name="media:call.mp4",
                        speaker_voiceprint=[1.0, 0.0],
                        local_cluster_id=1,
                    )
                    for index in range(3)
                ],
                dialog_id,
            )
            speaker_id = speaker_rows[0].speaker_id
            unknown = repository.insert_assigned_result(
                TranscriptionResult(
                    source="remote",
                    started_at=4.8,
                    ended_at=9.0,
                    recognized_at=10.0,
                    language="ru",
                    language_probability=0.9,
                    text="weak residual",
                    device_name="media:call.mp4",
                    voiceprint_quality={"is_confident_voiceprint": False},
                ),
                dialog_id,
                speaker_id=None,
            )
            rows = repository.assign_residual_unknown_speakers(dialog_id)
            repository.close()

        repaired = [row for row in rows if row.id == unknown.id][0]
        self.assertEqual(speaker_id, repaired.speaker_id)

    def test_v1_voiceprints_do_not_match_v2_assignments(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Call").id
            with repository._conn:
                repository._conn.execute(
                    """
                    INSERT INTO speaker (
                        display_name, canonical_speaker_id, created_at, updated_at
                    )
                    VALUES ('Legacy', NULL, 1.0, 1.0)
                    """
                )
                legacy_speaker_id = int(repository._conn.execute(
                    "SELECT id FROM speaker WHERE display_name = 'Legacy'"
                ).fetchone()["id"])
                repository._conn.execute(
                    """
                    INSERT INTO speaker_voiceprint (
                        speaker_id, embedding_model, embedding_version, vector_json,
                        source_utterance_id, created_at
                    )
                    VALUES (?, 'local_fft_bands', '1', ?, NULL, 1.0)
                    """,
                    (legacy_speaker_id, json.dumps([1.0, 0.0])),
                )
            row = repository.insert(
                TranscriptionResult(
                    source="remote",
                    started_at=1.0,
                    ended_at=2.0,
                    recognized_at=3.0,
                    language="en",
                    language_probability=0.9,
                    text="new",
                    device_name="monitor",
                    speaker_voiceprint=[1.0, 0.0],
                ),
                dialog_id,
            )
            repository.close()

        self.assertNotEqual(legacy_speaker_id, row.speaker_id)

    def test_ambiguous_voiceprint_creates_new_speaker(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Call").id
            first = repository.insert(
                TranscriptionResult(
                    source="remote",
                    started_at=1.0,
                    ended_at=2.0,
                    recognized_at=3.0,
                    language="en",
                    language_probability=0.9,
                    text="first",
                    device_name="monitor",
                    speaker_voiceprint=[1.0, 0.0],
                ),
                dialog_id,
            )
            second_vector = [0.95, math.sqrt(1.0 - 0.95 * 0.95)]
            second = repository.insert(
                TranscriptionResult(
                    source="remote",
                    started_at=4.0,
                    ended_at=5.0,
                    recognized_at=6.0,
                    language="en",
                    language_probability=0.9,
                    text="second",
                    device_name="monitor",
                    speaker_voiceprint=second_vector,
                ),
                dialog_id,
            )
            middle = [
                first_value + second_value
                for first_value, second_value in zip([1.0, 0.0], second_vector)
            ]
            middle_norm = math.sqrt(sum(value * value for value in middle))
            middle = [value / middle_norm for value in middle]
            ambiguous = repository.insert(
                TranscriptionResult(
                    source="remote",
                    started_at=7.0,
                    ended_at=8.0,
                    recognized_at=9.0,
                    language="en",
                    language_probability=0.9,
                    text="ambiguous",
                    device_name="monitor",
                    speaker_voiceprint=middle,
                ),
                dialog_id,
            )
            speakers = repository.list_speakers()
            repository.close()

        self.assertNotEqual(first.speaker_id, second.speaker_id)
        self.assertNotEqual(first.speaker_id, ambiguous.speaker_id)
        self.assertNotEqual(second.speaker_id, ambiguous.speaker_id)
        self.assertEqual(3, len(speakers))

    def test_rename_and_merge_update_chat_display_and_future_matches(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Call").id
            first = repository.insert(
                TranscriptionResult(
                    source="remote",
                    started_at=1.0,
                    ended_at=2.0,
                    recognized_at=3.0,
                    language="en",
                    language_probability=0.9,
                    text="first",
                    device_name="monitor",
                    speaker_voiceprint=[1.0, 0.0],
                ),
                dialog_id,
            )
            second = repository.insert(
                TranscriptionResult(
                    source="remote",
                    started_at=4.0,
                    ended_at=5.0,
                    recognized_at=6.0,
                    language="en",
                    language_probability=0.9,
                    text="second",
                    device_name="monitor",
                    speaker_voiceprint=[0.0, 1.0],
                ),
                dialog_id,
            )

            repository.rename_speaker(first.speaker_id, "Алексей")
            repository.merge_speakers([second.speaker_id], first.speaker_id)
            future = repository.insert(
                TranscriptionResult(
                    source="remote",
                    started_at=7.0,
                    ended_at=8.0,
                    recognized_at=9.0,
                    language="en",
                    language_probability=0.9,
                    text="future",
                    device_name="monitor",
                    speaker_voiceprint=[0.0, 0.999],
                ),
                dialog_id,
            )
            rows = repository.list_utterances(dialog_id)
            repository.close()

        self.assertEqual(first.speaker_id, future.speaker_id)
        self.assertEqual(["Алексей", "Алексей", "Алексей"], [row.speaker_display_name for row in rows])

    def test_rebuild_dialog_speakers_reduces_fragmented_default_speakers(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Imported").id
            with repository._lock, repository._conn:
                for index, vector in enumerate(
                    [[1.0, 0.0], [0.999, 0.001], [0.998, 0.002],
                     [0.0, 1.0], [0.001, 0.999], [0.002, 0.998]],
                    start=1,
                ):
                    speaker_id = repository._create_speaker_locked()
                    repository._insert_result_locked(
                        TranscriptionResult(
                            source="remote",
                            started_at=float(index),
                            ended_at=float(index) + 1.0,
                            recognized_at=float(index) + 2.0,
                            language="ru",
                            language_probability=0.9,
                            text=f"phrase {index}",
                            device_name="media:call.mp4",
                            speaker_voiceprint=vector,
                        ),
                        dialog_id,
                        speaker_id=speaker_id,
                    )

            rebuilt_rows = repository.rebuild_dialog_speakers(dialog_id)
            speakers = repository.list_speakers()
            repository.close()

        speaker_ids = {row.speaker_id for row in rebuilt_rows if row.speaker_id is not None}
        self.assertEqual(2, len(speaker_ids))
        self.assertEqual(2, len(speakers))

    def test_rebuild_prefers_current_neural_voiceprint_and_preserves_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Imported").id
            neural = [1.0] + ([0.0] * 255)
            legacy_vectors = [
                [1.0] + ([0.0] * 63),
                [-1.0] + ([0.0] * 63),
            ]
            utterance_ids: list[int] = []
            with repository._lock, repository._conn:
                for index, legacy in enumerate(legacy_vectors):
                    speaker_id = repository._create_speaker_locked()
                    utterance = repository._insert_result_locked(
                        TranscriptionResult(
                            source="remote",
                            started_at=float(index * 4),
                            ended_at=float(index * 4 + 4),
                            recognized_at=10.0 + index,
                            language="en",
                            language_probability=0.9,
                            text=f"phrase {index}",
                            device_name="media:call.wav",
                            speaker_voiceprint=legacy,
                            clustering_voiceprint=neural,
                            voiceprint_quality={
                                "is_confident_voiceprint": False,
                                "voiceprint_window_count": 1,
                                "speech_duration": 4.0,
                            },
                            allow_context_speaker_assignment=index == 0,
                        ),
                        dialog_id,
                        speaker_id=speaker_id,
                    )
                    utterance_ids.append(utterance.id)

            rebuilt_rows = repository.rebuild_dialog_speakers(dialog_id)
            promoted_voiceprints = repository._conn.execute(
                "SELECT COUNT(*) AS count FROM speaker_voiceprint"
            ).fetchone()["count"]
            context_flags = [
                int(row["allow_context_speaker_assignment"])
                for row in repository._conn.execute(
                    """
                    SELECT allow_context_speaker_assignment
                    FROM utterances
                    WHERE id IN (?, ?)
                    ORDER BY started_at ASC
                    """,
                    tuple(utterance_ids),
                ).fetchall()
            ]
            repository.close()

        speaker_ids = [row.speaker_id for row in rebuilt_rows]
        self.assertIsNotNone(speaker_ids[0])
        self.assertEqual(speaker_ids[0], speaker_ids[1])
        self.assertEqual(0, promoted_voiceprints)
        self.assertEqual([1, 0], context_flags)

    def test_rebuild_keeps_four_recording_wide_neural_clusters(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("AMI-shaped import").id
            vectors: list[tuple[list[float], list[float]]] = []
            for speaker_index in range(4):
                first = [0.0] * 256
                second = [0.0] * 256
                first[speaker_index * 2] = 1.0
                second[speaker_index * 2] = 0.35
                second[(speaker_index * 2) + 1] = 0.93675
                vectors.append((first, second))

            with repository._lock, repository._conn:
                ordered_vectors = [pair[0] for pair in vectors] + [
                    pair[1] for pair in vectors
                ]
                for index, vector in enumerate(ordered_vectors):
                    speaker_id = repository._create_speaker_locked()
                    repository._insert_result_locked(
                        TranscriptionResult(
                            source="remote",
                            started_at=float(index * 2),
                            ended_at=float(index * 2 + 1),
                            recognized_at=20.0 + index,
                            language="en",
                            language_probability=0.9,
                            text=f"turn {index}",
                            device_name="media:ami.wav",
                            clustering_voiceprint=vector,
                            voiceprint_quality={
                                "is_confident_voiceprint": False,
                                "voiceprint_window_count": 1,
                                "speech_duration": 1.0,
                            },
                        ),
                        dialog_id,
                        speaker_id=speaker_id,
                    )

            rebuilt_rows = repository.rebuild_dialog_speakers(dialog_id)
            repository.close()

        speaker_ids = [row.speaker_id for row in rebuilt_rows]
        self.assertNotIn(None, speaker_ids)
        self.assertEqual(4, len(set(speaker_ids)))
        self.assertEqual(speaker_ids[:4], speaker_ids[4:])

    def test_authoritative_plan_is_injective_within_one_recording(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            seed_dialog_id = repository.create_dialog("Known speaker").id
            known_speaker_id = _seed_confirmed_speaker(
                repository,
                seed_dialog_id,
                legacy=[1.0, 0.0],
                neural=[1.0, 0.0, 0.0],
            )
            target_dialog_id = repository.create_dialog("Community recording").id

            plan = repository.plan_speaker_clusters(
                [
                    _authoritative_cluster_result(1),
                    _authoritative_cluster_result(2),
                ],
                dialog_id=target_dialog_id,
                allow_short_neural_clusters=True,
            )
            repository.close()

        assigned_known = {
            cluster_id
            for cluster_id, speaker_id in plan.assignments.items()
            if speaker_id == known_speaker_id
        }
        unassigned = {
            cluster_id
            for cluster_id, speaker_id in plan.assignments.items()
            if speaker_id is None
        }
        self.assertEqual(1, len(assigned_known))
        self.assertEqual(1, len(unassigned))
        self.assertEqual(unassigned, set(plan.provisional_cluster_ids))

    def test_authoritative_plan_reuses_identity_across_recordings(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            seed_dialog_id = repository.create_dialog("Known speaker").id
            known_speaker_id = _seed_confirmed_speaker(
                repository,
                seed_dialog_id,
                legacy=[1.0, 0.0],
                neural=[1.0, 0.0, 0.0],
            )
            target_dialog_id = repository.create_dialog("Separate recordings").id

            first_plan = repository.plan_speaker_clusters(
                [_authoritative_cluster_result(1)],
                dialog_id=target_dialog_id,
                allow_short_neural_clusters=True,
            )
            second_plan = repository.plan_speaker_clusters(
                [_authoritative_cluster_result(2)],
                dialog_id=target_dialog_id,
                allow_short_neural_clusters=True,
            )
            repository.close()

        self.assertEqual({1: known_speaker_id}, first_plan.assignments)
        self.assertEqual({2: known_speaker_id}, second_plan.assignments)
        self.assertEqual(frozenset(), first_plan.provisional_cluster_ids)
        self.assertEqual(frozenset(), second_plan.provisional_cluster_ids)

    def test_duplicate_repair_respects_community_recording_cannot_link(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Community recording").id
            first_id = _seed_confirmed_speaker(
                repository,
                dialog_id,
                legacy=[1.0, 0.0],
                neural=[1.0, 0.0, 0.0],
            )
            second_id = _seed_confirmed_speaker(
                repository,
                dialog_id,
                legacy=[0.999, 0.001],
                neural=[0.999, 0.001, 0.0],
                started_at=10.0,
            )
            _record_speaker_assignments(
                repository,
                dialog_id,
                "community-same-recording",
                {1: first_id, 2: second_id},
            )

            merged = repository.repair_speaker_duplicates()
            first_canonical = repository.resolve_canonical_speaker_id(first_id)
            second_canonical = repository.resolve_canonical_speaker_id(second_id)
            repository.close()

        self.assertEqual(0, merged)
        self.assertNotEqual(first_canonical, second_canonical)

    def test_duplicate_repair_allows_match_across_community_recordings(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            first_dialog_id = repository.create_dialog("First recording").id
            second_dialog_id = repository.create_dialog("Second recording").id
            first_id = _seed_confirmed_speaker(
                repository,
                first_dialog_id,
                legacy=[1.0, 0.0],
                neural=[1.0, 0.0, 0.0],
            )
            second_id = _seed_confirmed_speaker(
                repository,
                second_dialog_id,
                legacy=[0.999, 0.001],
                neural=[0.999, 0.001, 0.0],
                started_at=10.0,
            )
            _record_speaker_assignments(
                repository,
                first_dialog_id,
                "community-first-recording",
                {1: first_id},
            )
            _record_speaker_assignments(
                repository,
                second_dialog_id,
                "community-second-recording",
                {1: second_id},
            )

            merged = repository.repair_speaker_duplicates()
            first_canonical = repository.resolve_canonical_speaker_id(first_id)
            second_canonical = repository.resolve_canonical_speaker_id(second_id)
            repository.close()

        self.assertEqual(1, merged)
        self.assertEqual(first_canonical, second_canonical)

    def test_manual_merge_overrides_community_recording_cannot_link(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Community recording").id
            first_id = _seed_confirmed_speaker(
                repository,
                dialog_id,
                legacy=[1.0, 0.0],
                neural=[1.0, 0.0, 0.0],
            )
            second_id = _seed_confirmed_speaker(
                repository,
                dialog_id,
                legacy=[0.999, 0.001],
                neural=[0.999, 0.001, 0.0],
                started_at=10.0,
            )
            _record_speaker_assignments(
                repository,
                dialog_id,
                "community-manual-merge",
                {1: first_id, 2: second_id},
            )

            repository.merge_speakers([second_id], first_id)
            first_canonical = repository.resolve_canonical_speaker_id(first_id)
            second_canonical = repository.resolve_canonical_speaker_id(second_id)
            repository.close()

        self.assertEqual(first_canonical, second_canonical)

    def test_duplicate_repair_resolves_canonical_alias_in_cannot_link(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Community recording").id
            first_id = _seed_confirmed_speaker(
                repository,
                dialog_id,
                legacy=[1.0, 0.0],
                neural=[1.0, 0.0, 0.0],
            )
            second_id = _seed_confirmed_speaker(
                repository,
                dialog_id,
                legacy=[0.999, 0.001],
                neural=[0.999, 0.001, 0.0],
                started_at=10.0,
            )
            third_id = _seed_confirmed_speaker(
                repository,
                dialog_id,
                legacy=[1.0, 0.0],
                neural=[1.0, 0.0, 0.0],
                count=5,
                started_at=20.0,
            )
            _record_speaker_assignments(
                repository,
                dialog_id,
                "community-alias-source",
                {1: first_id, 2: second_id},
            )
            _record_speaker_assignments(
                repository,
                dialog_id,
                "community-alias-target",
                {1: third_id},
            )
            repository.merge_speakers([first_id], third_id)

            merged = repository.repair_speaker_duplicates()
            first_canonical = repository.resolve_canonical_speaker_id(first_id)
            second_canonical = repository.resolve_canonical_speaker_id(second_id)
            third_canonical = repository.resolve_canonical_speaker_id(third_id)
            repository.close()

        self.assertEqual(0, merged)
        self.assertEqual(first_canonical, third_canonical)
        self.assertNotEqual(second_canonical, third_canonical)

    def test_duplicate_repair_cannot_bypass_community_link_transitively(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Community recording").id
            first_id = _seed_confirmed_speaker(
                repository,
                dialog_id,
                legacy=[1.0, 0.0],
                neural=[1.0, 0.0, 0.0],
            )
            second_id = _seed_confirmed_speaker(
                repository,
                dialog_id,
                legacy=[0.999, 0.001],
                neural=[0.999, 0.001, 0.0],
                started_at=10.0,
            )
            third_id = _seed_confirmed_speaker(
                repository,
                dialog_id,
                legacy=[1.0, 0.0],
                neural=[1.0, 0.0, 0.0],
                count=5,
                started_at=20.0,
            )
            _record_speaker_assignments(
                repository,
                dialog_id,
                "community-transitive-source",
                {1: first_id, 2: second_id},
            )
            _record_speaker_assignments(
                repository,
                dialog_id,
                "community-transitive-target",
                {1: third_id},
            )

            merged = repository.repair_speaker_duplicates()
            canonical_ids = {
                speaker_id: repository.resolve_canonical_speaker_id(speaker_id)
                for speaker_id in (first_id, second_id, third_id)
            }
            repository.close()

        self.assertEqual(1, merged)
        self.assertEqual(2, len(set(canonical_ids.values())))
        self.assertNotEqual(canonical_ids[first_id], canonical_ids[second_id])
        self.assertEqual(canonical_ids[first_id], canonical_ids[third_id])

    def test_duplicate_repair_keeps_legacy_recording_merge_behavior(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Legacy recording").id
            first_id = _seed_confirmed_speaker(
                repository,
                dialog_id,
                legacy=[1.0, 0.0],
                neural=[1.0, 0.0, 0.0],
            )
            second_id = _seed_confirmed_speaker(
                repository,
                dialog_id,
                legacy=[0.999, 0.001],
                neural=[0.999, 0.001, 0.0],
                started_at=10.0,
            )
            _record_speaker_assignments(
                repository,
                dialog_id,
                "legacy-same-recording",
                {1: first_id, 2: second_id},
                backend="legacy",
            )

            merged = repository.repair_speaker_duplicates()
            first_canonical = repository.resolve_canonical_speaker_id(first_id)
            second_canonical = repository.resolve_canonical_speaker_id(second_id)
            repository.close()

        self.assertEqual(1, merged)
        self.assertEqual(first_canonical, second_canonical)

    def test_duplicate_repair_complete_link_blocks_legacy_similarity_chain(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database = Path(temp_dir) / "test.sqlite3"
            repository = TranscriptRepository(database)
            dialog_id = repository.create_dialog("Similarity chain").id

            def vector(degrees: float) -> list[float]:
                radians = math.radians(degrees)
                return [math.cos(radians), math.sin(radians)]

            first_id = _seed_confirmed_speaker(
                repository,
                dialog_id,
                legacy=vector(0.0),
                neural=[1.0, 0.0, 0.0],
            )
            middle_id = _seed_confirmed_speaker(
                repository,
                dialog_id,
                legacy=vector(7.0),
                neural=[1.0, 0.0, 0.0],
                started_at=10.0,
            )
            last_id = _seed_confirmed_speaker(
                repository,
                dialog_id,
                legacy=vector(14.0),
                neural=[1.0, 0.0, 0.0],
                started_at=20.0,
            )

            first_pass = repository.repair_speaker_duplicates()
            repository.close()

            # initialize() runs duplicate repair too.  Reopening therefore
            # proves that the endpoint constraint survives a later pass.
            repository = TranscriptRepository(database)
            second_pass = repository.repair_speaker_duplicates()
            canonical_ids = {
                speaker_id: repository.resolve_canonical_speaker_id(speaker_id)
                for speaker_id in (first_id, middle_id, last_id)
            }
            repository.close()

        self.assertEqual(1, first_pass)
        self.assertEqual(0, second_pass)
        self.assertEqual(2, len(set(canonical_ids.values())))
        self.assertNotEqual(canonical_ids[first_id], canonical_ids[last_id])

    def test_duplicate_repair_complete_link_blocks_chain_with_middle_as_target(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Weighted similarity chain").id

            def vector(degrees: float) -> list[float]:
                radians = math.radians(degrees)
                return [math.cos(radians), math.sin(radians)]

            first_id = _seed_confirmed_speaker(
                repository,
                dialog_id,
                legacy=vector(0.0),
                neural=[1.0, 0.0, 0.0],
            )
            middle_id = _seed_confirmed_speaker(
                repository,
                dialog_id,
                legacy=vector(7.0),
                neural=[1.0, 0.0, 0.0],
                count=7,
                started_at=10.0,
            )
            last_id = _seed_confirmed_speaker(
                repository,
                dialog_id,
                legacy=vector(14.0),
                neural=[1.0, 0.0, 0.0],
                started_at=30.0,
            )

            first_pass = repository.repair_speaker_duplicates()
            second_pass = repository.repair_speaker_duplicates()
            canonical_ids = {
                speaker_id: repository.resolve_canonical_speaker_id(speaker_id)
                for speaker_id in (first_id, middle_id, last_id)
            }
            repository.close()

        self.assertEqual(1, first_pass)
        self.assertEqual(0, second_pass)
        self.assertEqual(middle_id, canonical_ids[middle_id])
        self.assertNotEqual(canonical_ids[first_id], canonical_ids[last_id])

    def test_duplicate_repair_complete_link_checks_neural_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Neural similarity chain").id

            def neural_vector(degrees: float) -> list[float]:
                radians = math.radians(degrees)
                return [math.cos(radians), math.sin(radians), 0.0]

            first_id = _seed_confirmed_speaker(
                repository,
                dialog_id,
                legacy=[1.0, 0.0],
                neural=neural_vector(0.0),
            )
            middle_id = _seed_confirmed_speaker(
                repository,
                dialog_id,
                legacy=[1.0, 0.0],
                neural=neural_vector(20.0),
                started_at=10.0,
            )
            last_id = _seed_confirmed_speaker(
                repository,
                dialog_id,
                legacy=[1.0, 0.0],
                neural=neural_vector(40.0),
                started_at=20.0,
            )

            first_pass = repository.repair_speaker_duplicates()
            second_pass = repository.repair_speaker_duplicates()
            canonical_ids = {
                speaker_id: repository.resolve_canonical_speaker_id(speaker_id)
                for speaker_id in (first_id, middle_id, last_id)
            }
            repository.close()

        self.assertEqual(1, first_pass)
        self.assertEqual(0, second_pass)
        self.assertEqual(2, len(set(canonical_ids.values())))
        self.assertNotEqual(canonical_ids[first_id], canonical_ids[last_id])

    def test_rebuild_preserves_authoritative_community_speakers_and_mapping(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Community rebuild").id
            first_id = _seed_confirmed_speaker(
                repository,
                dialog_id,
                legacy=[1.0, 0.0],
                neural=[1.0, 0.0, 0.0],
            )
            second_id = _seed_confirmed_speaker(
                repository,
                dialog_id,
                legacy=[0.9999, 0.0001],
                neural=[0.9999, 0.0001, 0.0],
                started_at=10.0,
            )
            _record_speaker_assignments(
                repository,
                dialog_id,
                "community-rebuild",
                {1: first_id, 2: second_id},
            )
            before = repository.list_utterances(dialog_id)

            rebuilt = repository.rebuild_dialog_speakers(dialog_id)
            repair_count = repository.repair_speaker_duplicates()
            mapping_rows = repository._conn.execute(
                """
                SELECT local_cluster_id, speaker_id
                FROM recording_speaker
                ORDER BY local_cluster_id
                """
            ).fetchall()
            repository.close()

        self.assertEqual([row.id for row in before], [row.id for row in rebuilt])
        self.assertEqual(
            {first_id, second_id},
            {row.speaker_id for row in rebuilt},
        )
        self.assertEqual(0, repair_count)
        self.assertEqual(
            [(1, first_id), (2, second_id)],
            [
                (int(row["local_cluster_id"]), int(row["speaker_id"]))
                for row in mapping_rows
            ],
        )

    def test_authoritative_vectorless_cluster_gets_a_provisional_assignment(
        self,
    ) -> None:
        from pretty_listener.transcription import turns_to_assignment_results

        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Community import").id
            turn = SpeakerTurn(
                source="remote",
                started_at=1.0,
                ended_at=1.4,
                sample_rate=16_000,
                pcm_bytes=b"",
                device_name="media:call.wav",
                local_cluster_id=17,
                diarization_backend="pyannote-community-1",
            )
            cluster_results = turns_to_assignment_results([turn])

            plan = repository.plan_speaker_clusters(
                cluster_results,
                dialog_id=dialog_id,
            )
            repository.close()

        self.assertEqual(1, len(cluster_results))
        self.assertTrue(
            cluster_results[0].voiceprint_quality["authoritative_local_cluster"]
        )
        self.assertEqual({17: None}, plan.assignments)
        self.assertEqual(frozenset({17}), plan.provisional_cluster_ids)

    def test_speaker_activity_roundtrip_reassignment_and_dialog_cascade(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog_id = repository.create_dialog("Community import").id
            first_speaker_id = repository.create_speaker()
            second_speaker_id = repository.create_speaker()
            activities = [
                SpeakerActivity(
                    started_at=10.0,
                    ended_at=12.0,
                    local_cluster_id=1,
                    is_exclusive=False,
                    backend="pyannote-community-1",
                    model_revision="revision-1",
                ),
                SpeakerActivity(
                    started_at=11.0,
                    ended_at=13.0,
                    local_cluster_id=2,
                    is_exclusive=False,
                    backend="pyannote-community-1",
                    model_revision="revision-1",
                ),
                SpeakerActivity(
                    started_at=10.0,
                    ended_at=11.5,
                    local_cluster_id=1,
                    is_exclusive=True,
                    backend="pyannote-community-1",
                    model_revision="revision-1",
                ),
                SpeakerActivity(
                    started_at=11.5,
                    ended_at=13.0,
                    local_cluster_id=2,
                    is_exclusive=True,
                    backend="pyannote-community-1",
                    model_revision="revision-1",
                ),
            ]
            recording_id = repository.record_media_diarization(
                dialog_id=dialog_id,
                job_id="job-1",
                media_path="/calls/call.wav",
                relative_path="calls/call.wav",
                duration_seconds=3.0,
                backend="pyannote-community-1",
                model_revision="revision-1",
                activities=activities,
                assignments={1: first_speaker_id, 2: None},
            )

            roundtrip = repository.list_speaker_activities(dialog_id)
            regular = repository.list_speaker_activities(
                dialog_id,
                is_exclusive=False,
            )
            exclusive = repository.list_speaker_activities(
                dialog_id,
                is_exclusive=True,
            )
            repository.assign_recording_speaker(
                "job-1",
                2,
                second_speaker_id,
            )
            repository.assign_recording_speaker("job-1", 1, None)
            assignment_rows = repository._conn.execute(
                """
                SELECT local_cluster_id, speaker_id
                FROM recording_speaker
                WHERE recording_id = ?
                ORDER BY local_cluster_id
                """,
                (recording_id,),
            ).fetchall()
            recording_row = repository._conn.execute(
                """
                SELECT diarization_backend, diarization_model_revision
                FROM media_recording
                WHERE id = ?
                """,
                (recording_id,),
            ).fetchone()

            repository.delete_dialog(dialog_id)
            remaining = {
                table: int(
                    repository._conn.execute(
                        f"SELECT COUNT(*) AS count FROM {table}"
                    ).fetchone()["count"]
                )
                for table in (
                    "media_recording",
                    "speaker_activity",
                    "recording_speaker",
                )
            }
            repository.close()

        self.assertEqual(
            sorted(
                activities,
                key=lambda row: (row.started_at, row.ended_at),
            ),
            roundtrip,
        )
        self.assertEqual(activities[:2], regular)
        self.assertEqual(activities[2:], exclusive)
        self.assertEqual(
            [(1, None), (2, second_speaker_id)],
            [
                (int(row["local_cluster_id"]), row["speaker_id"])
                for row in assignment_rows
            ],
        )
        self.assertEqual("pyannote-community-1", recording_row["diarization_backend"])
        self.assertEqual("revision-1", recording_row["diarization_model_revision"])
        self.assertEqual(
            {
                "media_recording": 0,
                "speaker_activity": 0,
                "recording_speaker": 0,
            },
            remaining,
        )

    def test_update_dialog_summary_text_preserves_generation_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog = repository.create_dialog("Call")
            original = repository.insert_dialog_summary(
                dialog.id,
                "model-id",
                "Model label",
                "summary-v3",
                "Original summary",
                7,
                created_at=10.0,
                completed_at=20.0,
            )

            edited = repository.update_dialog_summary_text(
                original.id,
                "  Corrected summary\nwith details.  ",
                expected_revision=original.revision,
            )
            persisted = repository.list_dialog_summaries(dialog.id)[0]
            updated_dialog = next(
                item for item in repository.list_dialogs() if item.id == dialog.id
            )
            repository.close()

        self.assertEqual("Corrected summary\nwith details.", edited.summary_text)
        self.assertEqual(2, edited.revision)
        self.assertGreater(edited.updated_at, original.updated_at)  # type: ignore[operator]
        self.assertEqual(original.created_at, edited.created_at)
        self.assertEqual(original.completed_at, edited.completed_at)
        self.assertEqual(original.model_name, edited.model_name)
        self.assertEqual(original.model_label, edited.model_label)
        self.assertEqual(original.prompt_version, edited.prompt_version)
        self.assertEqual(original.source_utterance_count, edited.source_utterance_count)
        self.assertEqual(edited, persisted)
        self.assertGreaterEqual(updated_dialog.updated_at, edited.updated_at or 0.0)

    def test_update_utterance_text_only_changes_editable_columns(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog = repository.create_dialog("Call")
            original = repository.insert(
                TranscriptionResult(
                    source="remote",
                    started_at=1.0,
                    ended_at=2.5,
                    recognized_at=3.0,
                    language="ru",
                    language_probability=0.87,
                    text="Ошибочная фраза",
                    device_name="monitor",
                    speaker_voiceprint=[1.0, 0.0],
                ),
                dialog.id,
            )
            before = dict(
                repository._conn.execute(
                    "SELECT * FROM utterances WHERE id = ?",
                    (original.id,),
                ).fetchone()
            )
            voiceprints_before = [
                tuple(row)
                for row in repository._conn.execute(
                    """
                    SELECT embedding_model, embedding_version, vector_json, quality_json
                    FROM utterance_voiceprint
                    WHERE utterance_id = ?
                    ORDER BY id
                    """,
                    (original.id,),
                ).fetchall()
            ]

            edited = repository.update_utterance_text(
                original.id,
                "  Исправленная фраза  ",
                expected_revision=original.revision,
            )
            after = dict(
                repository._conn.execute(
                    "SELECT * FROM utterances WHERE id = ?",
                    (original.id,),
                ).fetchone()
            )
            voiceprints_after = [
                tuple(row)
                for row in repository._conn.execute(
                    """
                    SELECT embedding_model, embedding_version, vector_json, quality_json
                    FROM utterance_voiceprint
                    WHERE utterance_id = ?
                    ORDER BY id
                    """,
                    (original.id,),
                ).fetchall()
            ]
            repository.close()

        self.assertEqual("Исправленная фраза", edited.text)
        self.assertEqual(2, edited.revision)
        self.assertGreater(edited.updated_at, original.updated_at)  # type: ignore[operator]
        for column, value in before.items():
            if column not in {"text", "revision", "updated_at"}:
                self.assertEqual(value, after[column], column)
        self.assertEqual(voiceprints_before, voiceprints_after)

    def test_stale_edit_is_rejected_across_repository_connections(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "test.sqlite3"
            first_repository = TranscriptRepository(path)
            dialog = first_repository.create_dialog("Call")
            summary = first_repository.insert_dialog_summary(
                dialog.id, "model", "Model", "v1", "First", 1
            )
            utterance = first_repository.insert(
                _result("self", 1.0, 2.0, 3.0, "Original", "mic"),
                dialog.id,
            )
            second_repository = TranscriptRepository(path)

            first_repository.update_dialog_summary_text(
                summary.id,
                "Fresh summary",
                expected_revision=summary.revision,
            )
            first_repository.update_utterance_text(
                utterance.id,
                "Fresh utterance",
                expected_revision=utterance.revision,
            )
            with self.assertRaises(RevisionConflictError) as summary_conflict:
                second_repository.update_dialog_summary_text(
                    summary.id,
                    "Stale summary",
                    expected_revision=summary.revision,
                )
            with self.assertRaises(RevisionConflictError) as utterance_conflict:
                second_repository.update_utterance_text(
                    utterance.id,
                    "Stale utterance",
                    expected_revision=utterance.revision,
                )
            summaries = second_repository.list_dialog_summaries(dialog.id)
            utterances = second_repository.list_utterances(dialog.id)
            second_repository.close()
            first_repository.close()

        self.assertEqual(1, summary_conflict.exception.expected_revision)
        self.assertEqual(2, summary_conflict.exception.actual_revision)
        self.assertEqual(1, utterance_conflict.exception.expected_revision)
        self.assertEqual(2, utterance_conflict.exception.actual_revision)
        self.assertEqual("Fresh summary", summaries[0].summary_text)
        self.assertEqual("Fresh utterance", utterances[0].text)

    def test_edit_text_validation_does_not_mutate_records(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog = repository.create_dialog("Call")
            summary = repository.insert_dialog_summary(
                dialog.id, "model", "Model", "v1", "Summary", 1
            )
            utterance = repository.insert(
                _result("self", 1.0, 2.0, 3.0, "Utterance", "mic"),
                dialog.id,
            )

            invalid_updates = (
                (repository.update_dialog_summary_text, summary.id, "  "),
                (repository.update_dialog_summary_text, summary.id, "bad\x00text"),
                (
                    repository.update_dialog_summary_text,
                    summary.id,
                    "s" * (MAX_DIALOG_SUMMARY_TEXT_LENGTH + 1),
                ),
                (repository.update_utterance_text, utterance.id, "\n\t"),
                (repository.update_utterance_text, utterance.id, "bad\x00text"),
                (
                    repository.update_utterance_text,
                    utterance.id,
                    "u" * (MAX_UTTERANCE_TEXT_LENGTH + 1),
                ),
            )
            for update, record_id, value in invalid_updates:
                with self.subTest(update=update.__name__, length=len(value)):
                    with self.assertRaises(ValueError):
                        update(record_id, value, expected_revision=1)
            with self.assertRaises(TypeError):
                repository.update_utterance_text(
                    utterance.id, "text", expected_revision=True
                )
            with self.assertRaises(ValueError):
                repository.update_dialog_summary_text(
                    summary.id, "text", expected_revision=0
                )
            stored_summary = repository.list_dialog_summaries(dialog.id)[0]
            stored_utterance = repository.list_utterances(dialog.id)[0]
            repository.close()

        self.assertEqual(("Summary", 1), (stored_summary.summary_text, stored_summary.revision))
        self.assertEqual(("Utterance", 1), (stored_utterance.text, stored_utterance.revision))

    def test_edit_rolls_back_when_dialog_activity_update_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            dialog = repository.create_dialog("Call")
            summary = repository.insert_dialog_summary(
                dialog.id, "model", "Model", "v1", "Summary", 1
            )
            utterance = repository.insert(
                _result("self", 1.0, 2.0, 3.0, "Utterance", "mic"),
                dialog.id,
            )
            repository._conn.execute(
                """
                CREATE TRIGGER reject_dialog_activity_update
                BEFORE UPDATE ON dialog
                BEGIN
                    SELECT RAISE(ABORT, 'activity update rejected');
                END
                """
            )
            repository._conn.commit()

            with self.assertRaises(sqlite3.IntegrityError):
                repository.update_dialog_summary_text(
                    summary.id, "Changed summary", expected_revision=1
                )
            with self.assertRaises(sqlite3.IntegrityError):
                repository.update_utterance_text(
                    utterance.id, "Changed utterance", expected_revision=1
                )
            summary_row = repository._conn.execute(
                "SELECT summary_text, revision FROM dialog_summary WHERE id = ?",
                (summary.id,),
            ).fetchone()
            utterance_row = repository._conn.execute(
                "SELECT text, revision FROM utterances WHERE id = ?",
                (utterance.id,),
            ).fetchone()
            repository.close()

        self.assertEqual(("Summary", 1), tuple(summary_row))
        self.assertEqual(("Utterance", 1), tuple(utterance_row))

    def test_edit_columns_are_backfilled_for_existing_database(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "old.sqlite3"
            connection = sqlite3.connect(path)
            connection.executescript(
                """
                CREATE TABLE dialog (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE dialog_summary (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dialog_id INTEGER NOT NULL REFERENCES dialog(id) ON DELETE CASCADE,
                    model_name TEXT NOT NULL,
                    model_label TEXT NOT NULL,
                    prompt_version TEXT NOT NULL,
                    summary_text TEXT NOT NULL,
                    source_utterance_count INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    completed_at REAL NOT NULL
                );
                INSERT INTO dialog (id, title, created_at, updated_at)
                VALUES (1, 'Old', 1.0, 2.0);
                INSERT INTO dialog_summary (
                    id, dialog_id, model_name, model_label, prompt_version,
                    summary_text, source_utterance_count, created_at, completed_at
                )
                VALUES (1, 1, 'model', 'Model', 'v1', 'Old summary', 1, 1.0, 2.0);
                """
            )
            connection.commit()
            connection.close()

            repository = TranscriptRepository(path)
            migrated = repository.list_dialog_summaries(1)[0]
            edited = repository.update_dialog_summary_text(
                migrated.id,
                "Edited summary",
                expected_revision=migrated.revision,
            )
            columns = {
                row["name"]
                for row in repository._conn.execute(
                    "PRAGMA table_info(dialog_summary)"
                ).fetchall()
            }
            repository.close()

        self.assertEqual(1, migrated.revision)
        self.assertEqual(migrated.completed_at, migrated.updated_at)
        self.assertEqual(("Edited summary", 2), (edited.summary_text, edited.revision))
        self.assertTrue({"revision", "updated_at"}.issubset(columns))


def _result(
    source: str,
    started_at: float,
    ended_at: float,
    recognized_at: float,
    text: str,
    device_name: str,
) -> TranscriptionResult:
    return TranscriptionResult(
        source=source,  # type: ignore[arg-type]
        started_at=started_at,
        ended_at=ended_at,
        recognized_at=recognized_at,
        language="en",
        language_probability=0.9,
        text=text,
        device_name=device_name,
    )


def _seed_confirmed_speaker(
    repository: TranscriptRepository,
    dialog_id: int,
    *,
    legacy: list[float],
    neural: list[float],
    count: int = 3,
    started_at: float = 0.0,
) -> int:
    speaker_id = repository.create_speaker()
    for index in range(count):
        start = started_at + index
        repository.insert_assigned_result(
            TranscriptionResult(
                source="remote",
                started_at=start,
                ended_at=start + 0.8,
                recognized_at=start + 1.0,
                language="en",
                language_probability=0.9,
                text=f"speaker {speaker_id} sample {index}",
                speaker_voiceprint=legacy,
                clustering_voiceprint=neural,
                voiceprint_quality={"is_confident_voiceprint": True},
            ),
            dialog_id,
            speaker_id,
            run_repairs=False,
        )
    return speaker_id


def _record_speaker_assignments(
    repository: TranscriptRepository,
    dialog_id: int,
    job_id: str,
    assignments: dict[int, int],
    *,
    backend: str = "pyannote-community-1",
) -> None:
    model_revision = (
        "community-revision"
        if backend == "pyannote-community-1"
        else "legacy-v1"
    )
    activities = [
        SpeakerActivity(
            started_at=float(index),
            ended_at=float(index + 1),
            local_cluster_id=cluster_id,
            is_exclusive=True,
            backend=backend,
            model_revision=model_revision,
        )
        for index, cluster_id in enumerate(sorted(assignments))
    ]
    repository.record_media_diarization(
        dialog_id=dialog_id,
        job_id=job_id,
        media_path=f"/{job_id}.wav",
        relative_path=f"{job_id}.wav",
        duration_seconds=float(len(activities)),
        backend=backend,
        model_revision=model_revision,
        activities=activities,
        assignments=assignments,
    )


def _authoritative_cluster_result(
    cluster_id: int,
    *,
    assigned_speaker_id: int | None = None,
) -> TranscriptionResult:
    return TranscriptionResult(
        source="remote",
        started_at=float(cluster_id),
        ended_at=float(cluster_id) + 2.0,
        recognized_at=0.0,
        language=None,
        language_probability=None,
        text="",
        speaker_voiceprint=[1.0, 0.0],
        clustering_voiceprint=[1.0, 0.0, 0.0],
        local_cluster_id=cluster_id,
        assigned_speaker_id=assigned_speaker_id,
        voiceprint_quality={
            "authoritative_local_cluster": True,
            "is_confident_voiceprint": True,
        },
    )


if __name__ == "__main__":
    unittest.main()
