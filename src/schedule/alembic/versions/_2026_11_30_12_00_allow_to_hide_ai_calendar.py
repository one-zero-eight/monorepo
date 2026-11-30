"""allow to hide ai calendar

Revision ID: c7e2a94d51b8
Revises: a1c4e8f9b203
Create Date: 2026-11-30 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c7e2a94d51b8"
down_revision: str | None = "a1c4e8f9b203"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users", sa.Column("ai_calendar_hidden", sa.Boolean(), server_default=sa.text("false"), nullable=False)
    )


def downgrade() -> None:
    op.drop_column("users", "ai_calendar_hidden")
