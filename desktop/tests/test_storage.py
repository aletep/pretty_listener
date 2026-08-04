from __future__ import annotations

import json
import math
import sqlite3
import tempfile
import unittest
from pathlib import Path

from pretty_listener.models import TranscriptionResult
from pretty_listener.neural_voiceprint import (
    WESPEAKER_EMBEDDING_MODEL,
    WESPEAKER_EMBEDDING_VERSION,
)
from pretty_listener.storage import LEGACY_DIALOG_TITLE, TranscriptRepository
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

    def test_context_assignment_does_not_promote_weak_voiceprint(self) -> None:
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

        self.assertEqual(known.speaker_id, repaired.speaker_id)
        self.assertEqual(0, promoted)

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


if __name__ == "__main__":
    unittest.main()
