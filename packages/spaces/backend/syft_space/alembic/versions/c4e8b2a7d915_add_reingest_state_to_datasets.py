"""add reingest state to datasets

Revision ID: c4e8b2a7d915
Revises: a6d3f1c8e2b7
Create Date: 2026-11-22 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4e8b2a7d915"
down_revision: str | None = "a6d3f1c8e2b7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the state and progress of a dataset's re-ingest.

    Nullable: NULL reads as "no re-ingest".
    """
    with op.batch_alter_table("datasets") as batch_op:
        batch_op.add_column(sa.Column("reingest_state", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("reingest_job", sa.JSON(), nullable=True))


def downgrade() -> None:
    """Drop the re-ingest state from ``datasets``."""
    with op.batch_alter_table("datasets") as batch_op:
        batch_op.drop_column("reingest_job")
        batch_op.drop_column("reingest_state")
