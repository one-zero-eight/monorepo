"""Add durable booking jobs.

Keep the old booking tasks and operations as history. The new worker does not run old tasks.

Revision ID: v2q3r4s5t6u7
Revises: u1p2q3r4s5t6
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "v2q3r4s5t6u7"
down_revision: str | None = "u1p2q3r4s5t6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "booking_jobs",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("stop_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("items", sa.JSON(), nullable=False),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("paused_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_booking_jobs_status", "booking_jobs", ["status"])
    op.create_index("ix_booking_jobs_created_at", "booking_jobs", ["created_at"])


def downgrade() -> None:
    op.drop_table("booking_jobs")
