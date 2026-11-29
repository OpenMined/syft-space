"""test sets

``test_sets`` and ``test_set_items``: named, versioned, frozen sets of
questions with their gold, for measuring retrieval on any dataset of the same
corpus. A trigger refuses any update of either table.

Downgrade drops both tables and the trigger function.

Revision ID: d2f6b8a4c1e9
Revises: c5a8e3f1d7b2
Create Date: 2026-11-22 09:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "d2f6b8a4c1e9"
down_revision: str | Sequence[str] | None = "c5a8e3f1d7b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FROZEN = """
CREATE FUNCTION test_sets_frozen() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'test sets are frozen: % is not updated', TG_TABLE_NAME;
END
$$ LANGUAGE plpgsql
"""


def upgrade() -> None:
    op.create_table(
        "test_sets",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column(
            "corpus",
            sa.String(length=200),
            nullable=False,
            comment="Which corpus the questions were written from",
        ),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("source", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("item_count", sa.Integer(), nullable=False),
        sa.Column("counts", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("digest", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name", "version", name="test_sets_version"),
    )
    op.create_table(
        "test_set_items",
        sa.Column("test_set_id", sa.String(length=64), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("qa_id", sa.String(length=64), nullable=True),
        sa.Column("job_id", sa.String(length=64), nullable=True),
        sa.Column("kind", sa.String(length=64), nullable=False),
        sa.Column("expected_behavior", sa.String(length=20), nullable=False),
        sa.Column("control", sa.Boolean(), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("answer", sa.Text(), nullable=False),
        sa.Column("gold_level", sa.String(length=16), nullable=False),
        sa.Column("gold", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(["test_set_id"], ["test_sets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("test_set_id", "position"),
    )
    op.execute(FROZEN)
    for table in ("test_sets", "test_set_items"):
        op.execute(
            f"CREATE TRIGGER {table}_frozen BEFORE UPDATE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION test_sets_frozen()"
        )


def downgrade() -> None:
    op.drop_table("test_set_items")
    op.drop_table("test_sets")
    op.execute("DROP FUNCTION test_sets_frozen()")
