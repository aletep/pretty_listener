"""Initial Pretty Listener cloud schema.

Revision ID: 20260804_0001
Revises:
Create Date: 2026-08-04
"""

from collections.abc import Sequence

from alembic import op

from pretty_listener_backend.db import Base, models

revision: str = "20260804_0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Metadata-driven creation keeps the first migration aligned across PostgreSQL
    # and the lightweight SQLite migration smoke test.
    _ = models
    Base.metadata.create_all(bind=op.get_bind(), checkfirst=False)


def downgrade() -> None:
    _ = models
    Base.metadata.drop_all(bind=op.get_bind(), checkfirst=False)

