"""retrieval evals

``retrieval_evals`` and ``retrieval_eval_results``: the endpoint's search
measured on the questions a run screened (the ``retrieval_eval`` setting),
one eval per job, its rows in the columns of ``search_comparison_results``.

Downgrade drops both tables.

Revision ID: f3b7d2e9a6c1
Revises: e8a1c4f2b9d3
Create Date: 2026-11-22 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "f3b7d2e9a6c1"
down_revision: str | Sequence[str] | None = "e8a1c4f2b9d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "retrieval_evals",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("target", sa.String(length=64), nullable=False),
        sa.Column("job_id", sa.String(length=64), nullable=True),
        sa.Column("endpoint", sa.String(length=120), nullable=False),
        sa.Column("depth", sa.Integer(), nullable=False),
        sa.Column("metrics_version", sa.Integer(), nullable=False),
        sa.Column("profile", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("profile_fingerprint", sa.String(length=64), nullable=True),
        sa.Column("settings_fingerprint", sa.String(length=64), nullable=True),
        sa.Column("corpus_fingerprint", sa.String(length=64), nullable=True),
        sa.Column("profile_error", sa.Text(), nullable=False),
        sa.Column("endpoint_mode", sa.String(length=20), nullable=False),
        sa.Column("settings", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("file_check_error", sa.Text(), nullable=False),
        sa.Column("error", sa.Text(), nullable=False),
        sa.Column("summary", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("job_id"),
    )
    op.create_index(
        "retrieval_evals_history", "retrieval_evals", ["target", "started_at"]
    )
    op.create_table(
        "retrieval_eval_results",
        sa.Column("eval_id", sa.String(length=64), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("qa_id", sa.String(length=64), nullable=False),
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
            ["eval_id"], ["retrieval_evals.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("eval_id", "position"),
        sa.UniqueConstraint("eval_id", "qa_id", name="retrieval_eval_results_qa"),
    )


def downgrade() -> None:
    op.drop_table("retrieval_eval_results")
    op.drop_index("retrieval_evals_history", table_name="retrieval_evals")
    op.drop_table("retrieval_evals")
