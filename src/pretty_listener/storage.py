from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Iterable

from .config import database_path
from .models import TranscriptionResult, Utterance


class TranscriptRepository:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or database_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self.initialize()

    def initialize(self) -> None:
        with self._lock, self._conn:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS utterances (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL CHECK(source IN ('self', 'remote')),
                    device_name TEXT,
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
            self._ensure_column("utterances", "device_name", "TEXT")
            self._conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_utterances_started_at
                ON utterances(started_at, id)
                """
            )

    def insert(self, result: TranscriptionResult) -> Utterance:
        with self._lock, self._conn:
            cursor = self._conn.execute(
                """
                INSERT INTO utterances (
                    source,
                    device_name,
                    started_at,
                    ended_at,
                    recognized_at,
                    language,
                    language_probability,
                    text,
                    duration_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    result.source,
                    result.device_name,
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
        return Utterance(
            id=utterance_id,
            source=result.source,
            device_name=result.device_name,
            started_at=result.started_at,
            ended_at=result.ended_at,
            recognized_at=result.recognized_at,
            language=result.language,
            language_probability=result.language_probability,
            text=result.text,
            duration_ms=result.duration_ms,
        )

    def list_utterances(self) -> list[Utterance]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, source, device_name, started_at, ended_at, recognized_at, language,
                       language_probability, text, duration_ms
                FROM utterances
                ORDER BY started_at ASC, id ASC
                """
            ).fetchall()
        return [self._row_to_utterance(row) for row in rows]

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
            device_name=row["device_name"],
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


def insert_many(
    repository: TranscriptRepository, results: Iterable[TranscriptionResult]
) -> list[Utterance]:
    return [repository.insert(result) for result in results]
