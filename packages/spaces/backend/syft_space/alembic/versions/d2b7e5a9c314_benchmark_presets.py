"""benchmark presets

``benchmark_presets``: setup values saved under a name, per tenant.
``benchmark_targets.preset``: the preset an endpoint's settings started from.
Both added in place; the downgrade rebuilds benchmark_targets, which nothing
references.

Revision ID: d2b7e5a9c314
Revises: b930ead91a9e
Create Date: 2026-12-18 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d2b7e5a9c314"
down_revision: str | None = "b930ead91a9e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "benchmark_presets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=True),
        sa.Column("name", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("description", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("values", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "name", name="uq_benchmark_preset_name"),
    )
    op.create_index(
        op.f("ix_benchmark_presets_id"), "benchmark_presets", ["id"], unique=False
    )
    op.add_column(
        "benchmark_targets",
        sa.Column(
            "preset",
            sqlmodel.sql.sqltypes.AutoString(),
            nullable=False,
            server_default="",
        ),
    )


def downgrade() -> None:
    with op.batch_alter_table("benchmark_targets") as batch_op:
        batch_op.drop_column("preset")
    op.drop_index(op.f("ix_benchmark_presets_id"), table_name="benchmark_presets")
    op.drop_table("benchmark_presets")
