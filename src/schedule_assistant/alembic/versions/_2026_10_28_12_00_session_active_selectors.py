"""Replace session.block_id with active: {block: <id>}.

Revision ID: t0n1o2p3q4r5
Revises: s9m0n1o2p3q4
"""

from collections.abc import Sequence
from copy import deepcopy
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "t0n1o2p3q4r5"
down_revision: str | None = "s9m0n1o2p3q4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def migrate_session(session: dict[str, Any]) -> dict[str, Any]:
    migrated = deepcopy(session)
    block_id = migrated.pop("block_id", None)
    if not isinstance(block_id, str) or not block_id.strip():
        return migrated
    if migrated.get("active") is not None:
        raise ValueError(f"session cannot migrate both active and block_id={block_id!r}")
    migrated["active"] = {"block": block_id}
    return migrated


def migrate_components(components: list[dict[str, Any]]) -> list[dict[str, Any]]:
    migrated = deepcopy(components)
    for component in migrated:
        sessions = component.get("sessions")
        if not isinstance(sessions, list):
            continue
        component["sessions"] = [migrate_session(session) for session in sessions]
    return migrated


def upgrade() -> None:
    connection = op.get_bind()
    courses = sa.table(
        "courses",
        sa.column("name", sa.String),
        sa.column("components", sa.JSON),
    )
    meta = sa.table("config_meta", sa.column("id", sa.Integer), sa.column("revision", sa.Integer))
    changed = False
    for course in connection.execute(sa.select(courses)).mappings().all():
        migrated_components = migrate_components(course["components"] or [])
        if migrated_components != (course["components"] or []):
            connection.execute(
                courses.update().where(courses.c.name == course["name"]).values(components=migrated_components)
            )
            changed = True
    if changed:
        connection.execute(meta.update().values(revision=meta.c.revision + 1))


def downgrade() -> None:
    raise NotImplementedError("active block references are not restored to block_id.")
