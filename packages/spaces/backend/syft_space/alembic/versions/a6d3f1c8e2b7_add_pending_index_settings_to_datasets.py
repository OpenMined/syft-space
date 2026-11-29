"""add pending_index_settings to datasets

Revision ID: a6d3f1c8e2b7
Revises: b930ead91a9e
Create Date: 2026-11-22 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a6d3f1c8e2b7"
down_revision: str | None = "b930ead91a9e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the index settings that wait for a re-ingest.

    Nullable: NULL reads as "the index matches the configuration".
    """
    with op.batch_alter_table("datasets") as batch_op:
        batch_op.add_column(
            sa.Column("pending_index_settings", sa.JSON(), nullable=True)
        )


def downgrade() -> None:
    """Drop the pending index settings from ``datasets``."""
    with op.batch_alter_table("datasets") as batch_op:
        batch_op.drop_column("pending_index_settings")
