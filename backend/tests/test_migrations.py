from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
ALEMBIC_CONFIG = BACKEND_ROOT / "alembic.ini"
INITIAL_MIGRATION_SHA256 = "6bb5daa83629d96998897e716ca1e2339e02bf1bd238bfc9ea8bed9c0512c625"


def run_upgrade(database_url: str, revision: str = "head") -> None:
    environment = os.environ.copy()
    environment["DATABASE_URL"] = database_url
    subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(ALEMBIC_CONFIG), "upgrade", revision],
        cwd=BACKEND_ROOT,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )


def run_downgrade(database_url: str, revision: str) -> None:
    environment = os.environ.copy()
    environment["DATABASE_URL"] = database_url
    subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(ALEMBIC_CONFIG), "downgrade", revision],
        cwd=BACKEND_ROOT,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )


def assert_no_schema_drift(database_url: str) -> None:
    environment = os.environ.copy()
    environment["DATABASE_URL"] = database_url
    subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(ALEMBIC_CONFIG), "check"],
        cwd=BACKEND_ROOT,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )


def test_alembic_upgrade_on_empty_database(tmp_path: Path) -> None:
    database_path = tmp_path / "alembic-empty.sqlite3"
    database_url = f"sqlite+aiosqlite:///{database_path}"
    run_upgrade(database_url)
    assert_no_schema_drift(database_url)
    with sqlite3.connect(database_path) as connection:
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        revision = connection.execute("SELECT version_num FROM alembic_version").fetchone()
        usage_columns = {row[1] for row in connection.execute("PRAGMA table_info('usage_ledger')")}
        summary_columns = {
            row[1] for row in connection.execute("PRAGMA table_info('dialog_summary')")
        }
    assert revision == ("20260812_0002",)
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
    assert {"operation", "input_tokens", "output_tokens", "dialog_summary_id"}.issubset(
        usage_columns
    )
    assert {"idempotency_key", "request_sha256"}.issubset(summary_columns)


def test_initial_migration_is_static() -> None:
    migration_bytes = (BACKEND_ROOT / "migrations/versions/20260804_0001_initial.py").read_bytes()
    migration = migration_bytes.decode("utf-8")
    assert "Base.metadata" not in migration
    assert "op.create_table" in migration
    assert sha256(migration_bytes).hexdigest() == INITIAL_MIGRATION_SHA256


def test_upgrade_from_original_initial_migration_shape(tmp_path: Path) -> None:
    database_path = tmp_path / "alembic-from-original-0001.sqlite3"
    database_url = f"sqlite+aiosqlite:///{database_path}"

    run_upgrade(database_url, "20260804_0001")
    with sqlite3.connect(database_path) as connection:
        revision = connection.execute("SELECT version_num FROM alembic_version").fetchone()
        realtime_schema = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'realtime_event'"
        ).fetchone()
        sync_schema = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'sync_change'"
        ).fetchone()
    assert revision == ("20260804_0001",)
    assert realtime_schema is not None and "uq_realtime_event_cursor" in realtime_schema[0]
    assert sync_schema is not None and "uq_sync_change_cursor" in sync_schema[0]

    run_upgrade(database_url)
    assert_no_schema_drift(database_url)
    with sqlite3.connect(database_path) as connection:
        revision = connection.execute("SELECT version_num FROM alembic_version").fetchone()
        realtime_schema = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'realtime_event'"
        ).fetchone()
        sync_schema = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'sync_change'"
        ).fetchone()
    assert revision == ("20260812_0002",)
    assert realtime_schema is not None and "uq_realtime_event_cursor" not in realtime_schema[0]
    assert sync_schema is not None and "uq_sync_change_cursor" not in sync_schema[0]

    run_downgrade(database_url, "20260804_0001")
    with sqlite3.connect(database_path) as connection:
        realtime_schema = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'realtime_event'"
        ).fetchone()
        sync_schema = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'sync_change'"
        ).fetchone()
    assert realtime_schema is not None and "uq_realtime_event_cursor" in realtime_schema[0]
    assert sync_schema is not None and "uq_sync_change_cursor" in sync_schema[0]
    run_upgrade(database_url)
    assert_no_schema_drift(database_url)


@pytest.mark.integration
def test_alembic_upgrade_on_empty_postgresql() -> None:
    explicit_url = os.environ.get("TEST_DATABASE_URL")
    if explicit_url:
        run_upgrade(explicit_url, "20260804_0001")
        run_upgrade(explicit_url)
        assert_no_schema_drift(explicit_url)
        run_downgrade(explicit_url, "20260804_0001")
        run_upgrade(explicit_url)
        assert_no_schema_drift(explicit_url)
        return
    if os.environ.get("RUN_TESTCONTAINERS") != "1":
        pytest.skip("Set RUN_TESTCONTAINERS=1 or TEST_DATABASE_URL for PostgreSQL migration test")

    from testcontainers.postgres import PostgresContainer

    with PostgresContainer("postgres:16-alpine") as postgres:
        database_url = postgres.get_connection_url().replace(
            "postgresql+psycopg2://", "postgresql+asyncpg://"
        )
        run_upgrade(database_url, "20260804_0001")
        run_upgrade(database_url)
        assert_no_schema_drift(database_url)
        run_downgrade(database_url, "20260804_0001")
        run_upgrade(database_url)
        assert_no_schema_drift(database_url)
