from __future__ import annotations

import tempfile
import unittest
import sqlite3
from pathlib import Path

from pretty_listener.models import TranscriptionResult
from pretty_listener.storage import TranscriptRepository


class TranscriptRepositoryTest(unittest.TestCase):
    def test_insert_and_list_are_ordered_by_start_time(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = TranscriptRepository(Path(temp_dir) / "test.sqlite3")
            later = TranscriptionResult(
                source="self",
                started_at=20.0,
                ended_at=21.0,
                recognized_at=22.0,
                language="en",
                language_probability=0.9,
                text="later",
                device_name="mic",
            )
            earlier = TranscriptionResult(
                source="remote",
                started_at=10.0,
                ended_at=11.0,
                recognized_at=12.0,
                language="ru",
                language_probability=0.8,
                text="earlier",
                device_name="monitor",
            )

            repository.insert(later)
            repository.insert(earlier)
            rows = repository.list_utterances()
            repository.close()

        self.assertEqual(["earlier", "later"], [row.text for row in rows])
        self.assertEqual(["remote", "self"], [row.source for row in rows])
        self.assertEqual(["monitor", "mic"], [row.device_name for row in rows])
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
            repository.insert(
                TranscriptionResult(
                    source="remote",
                    started_at=4.0,
                    ended_at=5.0,
                    recognized_at=6.0,
                    language="en",
                    language_probability=0.9,
                    text="new row",
                    device_name="monitor",
                )
            )
            rows = repository.list_utterances()
            repository.close()

        self.assertEqual([None, "monitor"], [row.device_name for row in rows])
        self.assertEqual(["old row", "new row"], [row.text for row in rows])


if __name__ == "__main__":
    unittest.main()
