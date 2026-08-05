from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
ALEMBIC_CONFIG = BACKEND_ROOT / "alembic.ini"


def run_upgrade(database_url: str) -> None:
    environment = os.environ.copy()
    environment["DATABASE_URL"] = database_url
    subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(ALEMBIC_CONFIG), "upgrade", "head"],
        cwd=BACKEND_ROOT,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )


def test_alembic_upgrade_on_empty_database(tmp_path: Path) -> None:
    database_path = tmp_path / "alembic-empty.sqlite3"
    run_upgrade(f"sqlite+aiosqlite:///{database_path}")
    with sqlite3.connect(database_path) as connection:
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        revision = connection.execute("SELECT version_num FROM alembic_version").fetchone()
    assert revision == ("20260804_0001",)
    assert {
        "user_profile",
        "device",
        "dialog",
        "utterance",
        "sync_change",
        "transcription_session",
        "audio_chunk",
        "object_cleanup_task",
        "provider_config",
        "audit_event",
    }.issubset(tables)


def test_initial_migration_is_static() -> None:
    migration = (BACKEND_ROOT / "migrations/versions/20260804_0001_initial.py").read_text(
        encoding="utf-8"
    )
    assert "Base.metadata" not in migration
    assert "op.create_table" in migration


@pytest.mark.integration
def test_alembic_upgrade_on_empty_postgresql() -> None:
    explicit_url = os.environ.get("TEST_DATABASE_URL")
    if explicit_url:
        run_upgrade(explicit_url)
        return
    if os.environ.get("RUN_TESTCONTAINERS") != "1":
        pytest.skip("Set RUN_TESTCONTAINERS=1 or TEST_DATABASE_URL for PostgreSQL migration test")

    from testcontainers.postgres import PostgresContainer

    with PostgresContainer("postgres:16-alpine") as postgres:
        database_url = postgres.get_connection_url().replace(
            "postgresql+psycopg2://", "postgresql+asyncpg://"
        )
        run_upgrade(database_url)
