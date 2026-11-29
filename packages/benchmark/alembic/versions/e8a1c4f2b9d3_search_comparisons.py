"""search comparisons

``search_comparisons``, ``search_comparison_targets`` and
``search_comparison_results``: one test set searched on a list of targets,
each target's search profile at the start, and per question and target the
status, ranks, latency and top results. A comparison holds its test set
(``ON DELETE RESTRICT``).

Downgrade drops the three tables.

Revision ID: e8a1c4f2b9d3
Revises: d2f6b8a4c1e9
Create Date: 2026-11-22 15:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "e8a1c4f2b9d3"
down_revision: str | Sequence[str] | None = "d2f6b8a4c1e9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "search_comparisons",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("test_set_id", sa.String(length=64), nullable=False),
        sa.Column("targets", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("depth", sa.Integer(), nullable=False),
        sa.Column("query", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("metrics_version", sa.Integer(), nullable=False),
        sa.Column("job_id", sa.String(length=64), nullable=True),
        sa.Column("summary", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["test_set_id"], ["test_sets.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_search_comparisons_test_set_id"),
        "search_comparisons",
        ["test_set_id"],
    )
    op.create_index(
        op.f("ix_search_comparisons_job_id"), "search_comparisons", ["job_id"]
    )
    op.create_table(
        "search_comparison_targets",
        sa.Column("comparison_id", sa.String(length=64), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("target", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("endpoint", sa.String(length=120), nullable=False),
        sa.Column("profile", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("profile_fingerprint", sa.String(length=64), nullable=True),
        sa.Column("settings_fingerprint", sa.String(length=64), nullable=True),
        sa.Column("profile_error", sa.Text(), nullable=False),
        sa.Column("endpoint_mode", sa.String(length=20), nullable=False),
        sa.Column("settings", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("error", sa.Text(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["comparison_id"], ["search_comparisons.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("comparison_id", "position"),
        sa.UniqueConstraint(
            "comparison_id", "target", name="search_comparison_targets_target"
        ),
    )
    op.create_table(
        "search_comparison_results",
        sa.Column("comparison_id", sa.String(length=64), nullable=False),
        sa.Column("target", sa.String(length=64), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("qa_id", sa.String(length=64), nullable=True),
        sa.Column("kind", sa.String(length=64), nullable=False),
        sa.Column("control", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("error", sa.Text(), nullable=False),
        sa.Column(
            "article_ranks", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column(
            "answer_ranks", postgresql.JSONB(astext_type=sa.Text()), nullable=True
        ),
        sa.Column("first_article", sa.Integer(), nullable=True),
        sa.Column("first_answer", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Float(), nullable=True),
        sa.Column("results", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(
            ["comparison_id"], ["search_comparisons.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("comparison_id", "target", "position"),
    )


def downgrade() -> None:
    op.drop_table("search_comparison_results")
    op.drop_table("search_comparison_targets")
    op.drop_index(op.f("ix_search_comparisons_job_id"), table_name="search_comparisons")
    op.drop_index(
        op.f("ix_search_comparisons_test_set_id"), table_name="search_comparisons"
    )
    op.drop_table("search_comparisons")
