"""merge material types and retrieval evals

Joins the two heads that both revise ``c5a8e3f1d7b2``: material types
(``d8f2a6c4e1b9``) and test sets, search comparisons and retrieval evals
(``f3b7d2e9a6c1``). No schema change of its own.

Revision ID: b4e9c2a7d5f3
Revises: d8f2a6c4e1b9, f3b7d2e9a6c1
Create Date: 2026-12-16 18:00:00.000000

"""

from collections.abc import Sequence

revision: str = "b4e9c2a7d5f3"
down_revision: str | Sequence[str] | None = ("d8f2a6c4e1b9", "f3b7d2e9a6c1")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
