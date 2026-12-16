"""material types

``material_types``: each article's material type as a model named it before
generation, keyed by the article's text fingerprint, so a re-run does not pay
for it again (``generation/material.py``).

Downgrade drops the table; the types are named again on the next build.

Revision ID: d8f2a6c4e1b9
Revises: c5a8e3f1d7b2
Create Date: 2026-12-16 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d8f2a6c4e1b9"
down_revision: str | Sequence[str] | None = "c5a8e3f1d7b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "material_types",
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("version", sa.String(length=16), nullable=False),
        sa.Column("material_type", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("fingerprint"),
    )


def downgrade() -> None:
    op.drop_table("material_types")
