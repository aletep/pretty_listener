"""Add summary idempotency and token usage accounting.

Revision ID: 20260812_0002
Revises: 20260804_0001
Create Date: 2026-08-12
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20260812_0002"
down_revision: str | None = "20260804_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _drop_unique_constraint_if_present(table_name: str, constraint_name: str) -> None:
    bind = op.get_bind()
    constraints = sa.inspect(bind).get_unique_constraints(table_name)
    if any(constraint.get("name") == constraint_name for constraint in constraints):
        with op.batch_alter_table(table_name) as batch_op:
            batch_op.drop_constraint(constraint_name, type_="unique")


def upgrade() -> None:
    # 0001 shipped redundant UNIQUE constraints on both cursor primary keys.
    # SQLite persists them, while PostgreSQL folds them into the primary keys
    # during CREATE TABLE. Inspect first so both original 0001 shapes upgrade.
    _drop_unique_constraint_if_present("realtime_event", "uq_realtime_event_cursor")
    _drop_unique_constraint_if_present("sync_change", "uq_sync_change_cursor")

    with op.batch_alter_table("dialog_summary") as batch_op:
        batch_op.add_column(sa.Column("idempotency_key", sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column("request_sha256", sa.String(length=64), nullable=True))
        batch_op.create_unique_constraint(
            "uq_dialog_summary_owner_idempotency_key",
            ["owner_id", "idempotency_key"],
        )

    with op.batch_alter_table("usage_ledger") as batch_op:
        batch_op.add_column(sa.Column("dialog_summary_id", sa.Uuid(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "operation",
                sa.String(length=32),
                nullable=False,
                server_default="transcription",
            )
        )
        batch_op.add_column(
            sa.Column("input_tokens", sa.BigInteger(), nullable=False, server_default="0")
        )
        batch_op.add_column(
            sa.Column("output_tokens", sa.BigInteger(), nullable=False, server_default="0")
        )
        batch_op.create_foreign_key(
            "fk_usage_ledger_dialog_summary_id_dialog_summary",
            "dialog_summary",
            ["dialog_summary_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("usage_ledger") as batch_op:
        batch_op.drop_constraint(
            "fk_usage_ledger_dialog_summary_id_dialog_summary",
            type_="foreignkey",
        )
        batch_op.drop_column("output_tokens")
        batch_op.drop_column("input_tokens")
        batch_op.drop_column("operation")
        batch_op.drop_column("dialog_summary_id")

    with op.batch_alter_table("dialog_summary") as batch_op:
        batch_op.drop_constraint(
            "uq_dialog_summary_owner_idempotency_key",
            type_="unique",
        )
        batch_op.drop_column("request_sha256")
        batch_op.drop_column("idempotency_key")

    # Reproduce the actual original 0001 schema on downgrade. PostgreSQL
    # folded these redundant declarations away; SQLite retained them.
    if op.get_bind().dialect.name == "sqlite":
        with op.batch_alter_table("sync_change") as batch_op:
            batch_op.create_unique_constraint("uq_sync_change_cursor", ["cursor"])

        with op.batch_alter_table("realtime_event") as batch_op:
            batch_op.create_unique_constraint("uq_realtime_event_cursor", ["cursor"])
