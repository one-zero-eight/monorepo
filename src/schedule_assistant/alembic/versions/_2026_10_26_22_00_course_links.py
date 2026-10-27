"""Add optional Moodle URL on courses.

Revision ID: s9m0n1o2p3q4
Revises: r8l9m0n1o2p3
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "s9m0n1o2p3q4"
down_revision: str | None = "r8l9m0n1o2p3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("courses", sa.Column("moodle_url", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("courses", "moodle_url")
